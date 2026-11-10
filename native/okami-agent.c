/* MIT. U100+ 1.6.0 bridge: bounded JSON lines over an authenticated SSH exec.
 * No network listener, queue creation, queue receives, shell or arbitrary API.
 * Only the fixed diagnostic addresses below are read; process memory is never
 * written. Firmware identity is checked before memory reads or commands.
 */
#define _POSIX_C_SOURCE 200809L
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ipc.h>
#include <sys/msg.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define VERSION "0.2.0"
#define APP "/root/app_server/wifi_app_server_grit"
#define APP_MD5 "0afa5c641d1ce08bfa2f37a595d96461"
#define LIMIT 512
#define CACHE 64
static int allow_commands, compatible, lab_mode;
static char session[33];
struct request { char id[65], op[33], action[33]; };
struct cached { char id[65], action[33], reply[512]; };
static struct cached cache[CACHE];
static unsigned next_cache;
static double last_command;

static int lock_commands(void) {
    const char *path = lab_mode ? "/tmp/okami-control-command.lock" : "/root/okami-control/command.lock";
    int fd = open(path, O_WRONLY | O_CREAT, 0600);
    struct flock lock;
    memset(&lock, 0, sizeof(lock));
    lock.l_type = F_WRLCK;
    lock.l_whence = SEEK_SET;
    if (fd < 0 || fcntl(fd, F_SETLK, &lock)) {
        if (fd >= 0) close(fd);
        return -1;
    }
    /* Retain the descriptor until process exit, including across requests. */
    return fd;
}

static double monotonic(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
static int verify_firmware(void) {
    int descriptors[2], status;
    char output[128] = {0};
    if (sizeof(long) != 4 || pipe(descriptors)) return 0;
    pid_t child = fork();
    if (child == -1) { close(descriptors[0]); close(descriptors[1]); return 0; }
    if (!child) {
        close(descriptors[0]);
        dup2(descriptors[1], STDOUT_FILENO);
        close(descriptors[1]);
        execl("/bin/busybox", "busybox", "md5sum", APP, (char *)NULL);
        _exit(127);
    }
    close(descriptors[1]);
    ssize_t count = read(descriptors[0], output, sizeof(output)-1);
    close(descriptors[0]);
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
    return count >= 34 && WIFEXITED(status) && WEXITSTATUS(status) == 0 &&
           !strncmp(output, APP_MD5, 32) && output[32] == ' ';
}
/* Real /proc exe, plus the QEMU argv used only in the isolated clone. */
static pid_t find_process(const char *name) {
    DIR *directory = opendir("/proc");
    if (!directory) return 0;
    struct dirent *entry;
    pid_t found = 0;
    while ((entry = readdir(directory))) {
        if (!isdigit((unsigned char)entry->d_name[0])) continue;
        char path[96], value[1024];
        snprintf(path, sizeof(path), "/proc/%.12s/exe", entry->d_name);
        ssize_t count = readlink(path, value, sizeof(value)-1);
        if (count > 0) {
            value[count] = 0;
            char *base = strrchr(value, '/');
            if (base && !strcmp(base+1, name)) { found = (pid_t)atoi(entry->d_name); break; }
        }
        if (lab_mode) {
            snprintf(path, sizeof(path), "/proc/%.12s/cmdline", entry->d_name);
            int fd = open(path, O_RDONLY);
            count = fd < 0 ? 0 : read(fd, value, sizeof(value)-1);
            if (fd >= 0) close(fd);
            for (ssize_t i=0; i<count; ) {
                size_t length = strnlen(value+i, (size_t)(count-i));
                if (length && length < (size_t)(count-i)) {
                    char *base = strrchr(value+i, '/');
                    if (base && !strcmp(base+1, name)) { found = (pid_t)atoi(entry->d_name); break; }
                }
                i += (ssize_t)length+1;
            }
            if (found) break;
        }
    }
    closedir(directory);
    return found;
}
static int process_memory(pid_t pid, uintptr_t address, void *target, size_t length) {
    char path[64];
    snprintf(path, sizeof(path), "/proc/%ld/mem", (long)pid);
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    ssize_t result = pread(fd, target, length, (off_t)address);
    close(fd);
    return result == (ssize_t)length ? 0 : -1;
}
static const char *state_name(uint32_t state, uint32_t paused) {
    switch (state) {
    case 1: case 2: return paused ? "Pause" : "Standby";
    case 3: return "Malfunction";
    case 4: return "Hibernating";
    case 11: case 12: return "AutoClean";
    case 13: return "PlanningRect";
    case 14: return "SpotClean";
    case 15: return "SelectClean";
    case 20: return "PlanningLocation";
    case 21: return "DirectionControl";
    case 22: return "BackCharging";
    case 30: return "PileCharging";
    case 31: return "DirCharging";
    case 50: return "LocationAlarm";
    default: return "Unknown";
    }
}
static void error_reply(const char *id, const char *error) {
    printf("{\"id\":\"%s\",\"ok\":false,\"error\":\"%s\"}\n", id, error);
}
static void queue_json(int project) {
    key_t key = ftok("/", project);
    int id = key == (key_t)-1 ? -1 : msgget(key, 0);
    struct msqid_ds info;
    if (id < 0 || msgctl(id, IPC_STAT, &info)) {
        printf("{\"project\":%d,\"available\":false}", project);
    } else {
        printf("{\"project\":%d,\"available\":true,\"id\":%d,\"messages\":%lu,\"capacity\":%lu}",
               project, id, (unsigned long)info.msg_qnum, (unsigned long)info.msg_qbytes);
    }
}
static void inspect(const char *id) {
    pid_t app = find_process("wifi_app_server_grit"), slam = find_process("demo_rplidar");
    pid_t rescue = find_process("rescue");
    uint32_t first[23], second[23], paused=0, initialized=0;
    int status = 0;
    /* report_robot_state sends this exact 0x5c-byte structure. Do not widen
       these reads: unrelated globals later in memory contain credentials. */
    if (compatible && app && !process_memory(app, 0x4395c, first, sizeof(first)) &&
        !process_memory(app, 0x43e18, &paused, 4) &&
        !process_memory(app, 0x43e08, &initialized, 4) &&
        !process_memory(app, 0x4395c, second, sizeof(second)) &&
        !memcmp(first, second, sizeof(first)) && first[3] <= 100 && paused <= 1)
        status = 1;
    struct rusage usage;
    getrusage(RUSAGE_SELF, &usage);
    printf("{\"id\":\"%s\",\"ok\":true,\"version\":\"%s\",\"session\":\"%s\","
           "\"uid\":%ld,\"compatible\":%s,\"commands_enabled\":%s,\"helper_max_rss_kib\":%ld,"
           "\"uptime_s\":%.3f,\"processes\":{\"app_server\":%ld,\"slam\":%ld,\"rescue\":%ld},\"queues\":[",
           id, VERSION, session, (long)geteuid(), compatible ? "true":"false",
           allow_commands ? "true":"false", usage.ru_maxrss, monotonic(), (long)app, (long)slam, (long)rescue);
    queue_json(1); putchar(','); queue_json(2); putchar(','); queue_json(14);
    printf("],\"telemetry\":{\"available\":%s", status ? "true":"false");
    if (status) {
        printf(",\"source\":\"app_server_memory_snapshot\",\"initialized\":%s,"
               "\"state_raw\":%u,\"work_status\":\"%s\",\"paused\":%s,\"battery_percent\":%u,"
               "\"fan_raw\":%u,\"water_raw\":%u,\"error_raw\":%u,\"clean_area_raw\":%u,\"clean_time_raw\":%u",
               initialized ? "true":"false", first[0], state_name(first[0], paused), paused ? "true":"false",
               first[3], first[1], first[2], first[4], first[9], first[10]);
    }
    puts("}}");
}
static void whitespace(const char **p) { while (isspace((unsigned char)**p)) ++*p; }
static int string_field(const char **p, char *out, size_t length) {
    if (*(*p)++ != '"') return -1;
    size_t n=0;
    while (**p && **p != '"') {
        unsigned char c = (unsigned char)*(*p)++;
        if (c < 32 || c > 126 || c == '\\' || n+1 >= length) return -1;
        out[n++] = (char)c;
    }
    if (*(*p)++ != '"') return -1;
    out[n]=0;
    return 0;
}
static int parse(const char *line, struct request *request) {
    const char *p=line;
    unsigned fields=0;
    memset(request, 0, sizeof(*request));
    whitespace(&p);
    if (*p++ != '{') return -1;
    for (;;) {
        char key[32], value[65];
        whitespace(&p);
        if (string_field(&p,key,sizeof(key))) return -1;
        whitespace(&p);
        if (*p++ != ':') return -1;
        whitespace(&p);
        if (string_field(&p,value,sizeof(value))) return -1;
        unsigned bit;
        if (!strcmp(key,"id")) { bit=1; strcpy(request->id,value); }
        else if (!strcmp(key,"op") && strlen(value)<sizeof(request->op)) { bit=2; strcpy(request->op,value); }
        else if (!strcmp(key,"action") && strlen(value)<sizeof(request->action)) { bit=4; strcpy(request->action,value); }
        else return -1;
        if (fields & bit) return -1;
        fields |= bit;
        whitespace(&p);
        if (*p == '}') { ++p; break; }
        if (*p++ != ',') return -1;
    }
    whitespace(&p);
    if (*p || (fields & 3) != 3 || !request->id[0]) return -1;
    for (const char *s=request->id; *s; ++s)
        if (!isalnum((unsigned char)*s) && *s!='-' && *s!='_' && *s!='.') return -1;
    return 0;
}
static void command(const struct request *request) {
    const char *value;
    if (!strcmp(request->action,"clean")) value="AutoClean";
    else if (!strcmp(request->action,"pause")) value="Pause";
    else if (!strcmp(request->action,"dock")) value="BackCharging";
    else { error_reply(request->id,"unsupported_action"); return; }
    for (unsigned i=0; i<CACHE; ++i) {
        if (!strcmp(cache[i].id,request->id)) {
            if (strcmp(cache[i].action,request->action)) error_reply(request->id,"request_id_conflict");
            else puts(cache[i].reply);
            return;
        }
    }
    if (!allow_commands) { error_reply(request->id,"commands_disabled"); return; }
    if (!compatible || geteuid()!=0 || !verify_firmware()) { error_reply(request->id,"unsupported_firmware_or_uid"); return; }
    pid_t app = find_process("wifi_app_server_grit");
    if (!app || find_process("rescue") ||
        (!lab_mode && !find_process("demo_rplidar"))) { error_reply(request->id,"native_stack_unavailable"); return; }
    if (!lab_mode) {
        char path[64];
        struct stat installed, running;
        snprintf(path, sizeof(path), "/proc/%ld/exe", (long)app);
        if (stat(APP, &installed) || stat(path, &running) || installed.st_dev != running.st_dev ||
            installed.st_ino != running.st_ino) { error_reply(request->id,"firmware_process_changed"); return; }
    }
    double now=monotonic();
    if (now-last_command<0.5) { error_reply(request->id,"rate_limited"); return; }
    key_t key=ftok("/",1);
    int queue=key==(key_t)-1 ? -1:msgget(key,0);
    if (queue<0) { error_reply(request->id,"queue_unavailable"); return; }
    struct { long type; char body[4096]; } message;
    memset(&message,0,sizeof(message));
    message.type=1;
    snprintf(message.body,sizeof(message.body),"{\"ProtocolVersion\":\"1.0\",\"WorkStatus\":\"%s\"}",value);
    struct cached *saved=&cache[next_cache++%CACHE];
    strcpy(saved->id,request->id); strcpy(saved->action,request->action);
    int result=msgsnd(queue,&message,sizeof(message.body),IPC_NOWAIT);
    int code=errno;
    last_command=now;
    if (!result) snprintf(saved->reply,sizeof(saved->reply),
        "{\"id\":\"%s\",\"ok\":true,\"result\":\"queued\",\"action\":\"%s\",\"execution_confirmed\":false}",request->id,request->action);
    else snprintf(saved->reply,sizeof(saved->reply),
        "{\"id\":\"%s\",\"ok\":false,\"error\":\"%s\"}",request->id,code==EAGAIN?"queue_full":"queue_send_failed");
    puts(saved->reply);
}
int main(int argc, char **argv) {
    for (int i=1;i<argc;++i) {
        if (!strcmp(argv[i],"--allow-commands")) allow_commands=1;
        else if (!strcmp(argv[i],"--stdio")) {}
#ifdef OKAMI_TESTING
        else if (!strcmp(argv[i],"--lab")) lab_mode=1;
#endif
        else { fputs("Unsupported option\n",stderr); return 64; }
    }
    setvbuf(stdout,NULL,_IOLBF,0);
    if (allow_commands && lock_commands() < 0) {
        fputs("Command helper is already running or its lock is unavailable\n", stderr);
        return 73;
    }
    unsigned char random[16];
    int fd=open("/dev/urandom",O_RDONLY);
    if (fd<0 || read(fd,random,sizeof(random))!=(ssize_t)sizeof(random)) return 1;
    close(fd);
    for (unsigned i=0;i<sizeof(random);++i) snprintf(session+2*i,3,"%02x",random[i]);
    compatible=verify_firmware();
    printf("{\"event\":\"hello\",\"protocol\":1,\"version\":\"%s\",\"session\":\"%s\",\"compatible\":%s,\"commands_enabled\":%s}\n",
           VERSION,session,compatible?"true":"false",allow_commands?"true":"false");
    char line[LIMIT+2];
    while (fgets(line,sizeof(line),stdin)) {
        if (!strchr(line,'\n')) {
            int c; while ((c=getchar())!='\n' && c!=EOF) {}
            error_reply("","request_too_large_or_unterminated"); continue;
        }
        struct request request;
        if (parse(line,&request)) { error_reply("","invalid_request"); continue; }
        if (!strcmp(request.op,"inspect") && !request.action[0]) inspect(request.id);
        else if (!strcmp(request.op,"command")) command(&request);
        else error_reply(request.id,"unsupported_operation");
    }
    return ferror(stdin) ? 1:0;
}
