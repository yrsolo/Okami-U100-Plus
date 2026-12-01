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
#include <math.h>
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

#define VERSION "0.3.0"
#define APP "/root/app_server/wifi_app_server_grit"
#define APP_MD5 "0afa5c641d1ce08bfa2f37a595d96461"
#define LIMIT 2048
#define CACHE 64
static int allow_commands, compatible, lab_mode;
static char session[33];
struct request { char id[65], op[33], action[33], argument[1025]; };
struct cached { char id[65], action[33], argument[1025], reply[512]; };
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
static int queues_json(void) {
    FILE *stream = fopen("/proc/sysvipc/msg", "r");
    if (!stream) return -1;
    char line[512];
    if (!fgets(line, sizeof(line), stream)) { fclose(stream); return -1; }
    int count=0, total=0;
    key_t root_key=ftok("/", 1);
    while (fgets(line, sizeof(line), stream)) {
        long long key;
        int id, sender, receiver;
        unsigned int perms;
        unsigned long bytes, messages;
        if (sscanf(line, "%lld %d %o %lu %lu %d %d", &key, &id, &perms,
                   &bytes, &messages, &sender, &receiver)!=7) continue;
        ++total;
        if (count>=24) continue;
        struct msqid_ds info;
        int stat_ok=msgctl(id, IPC_STAT, &info)==0;
        if (count++) putchar(',');
        printf("{\"id\":%d,\"available\":true,\"key\":%lld,\"project\":",id,key);
        if (root_key!=(key_t)-1 && (((uint32_t)key & 0xffffffu)==((uint32_t)root_key & 0xffffffu)))
            printf("%u",(unsigned)((uint32_t)key>>24));
        else fputs("null",stdout);
        printf(",\"messages\":%lu,\"bytes\":%lu,\"capacity\":",messages,bytes);
        if (stat_ok) printf("%lu",(unsigned long)info.msg_qbytes); else fputs("null",stdout);
        printf(",\"sender_pid\":%d,\"receiver_pid\":%d}",sender,receiver);
    }
    fclose(stream);
    return total;
}
static void configuration_json(pid_t app) {
    uint32_t pointer=0, after=0, count=0, again=0;
    float points[120], second[120];
    int valid=compatible && app && !process_memory(app,0x43e28,&pointer,4) &&
        pointer>=0x10000 && pointer<0xc0000000 && !(pointer&3) &&
        !process_memory(app,pointer,&count,4) && count<=15 &&
        !process_memory(app,pointer+4,points,count*32) &&
        !process_memory(app,pointer+4,second,count*32) &&
        !memcmp(points,second,count*32) &&
        !process_memory(app,pointer,&again,4) && count==again &&
        !process_memory(app,0x43e28,&after,4) && pointer==after;
    if (valid) for (uint32_t i=0;i<count*8;++i)
        if (!isfinite(points[i]) || points[i]<-32767 || points[i]>32767) valid=0;
    printf(",\"map_configuration\":{\"forbidden_available\":%s,\"source\":\"app_server_config_cache\"",valid?"true":"false");
    if (valid) {
        fputs(",\"forbidden_points\":[",stdout);
        for (uint32_t i=0;i<count*4;++i)
            printf("%s[%.0f,%.0f]",i?",":"",points[2*i],-points[2*i+1]);
        putchar(']');
    }
    putchar('}');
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
    int queue_count=queues_json();
    printf("],\"queue_count\":%d,\"queues_truncated\":%s,\"telemetry\":{\"available\":%s",
           queue_count, queue_count>24 ? "true":"false", status ? "true":"false");
    if (status) {
        printf(",\"source\":\"app_server_memory_snapshot\",\"initialized\":%s,"
               "\"state_raw\":%u,\"work_status\":\"%s\",\"paused\":%s,\"battery_percent\":%u,"
               "\"fan_raw\":%u,\"water_raw\":%u,\"error_raw\":%u,\"clean_area_raw\":%u,\"clean_time_raw\":%u",
               initialized ? "true":"false", first[0], state_name(first[0], paused), paused ? "true":"false",
               first[3], first[1], first[2], first[11], first[9], first[10]);
    }
    putchar('}');
    configuration_json(app);
    puts("}");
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
        char key[32], value[1025];
        whitespace(&p);
        if (string_field(&p,key,sizeof(key))) return -1;
        whitespace(&p);
        if (*p++ != ':') return -1;
        whitespace(&p);
        if (string_field(&p,value,sizeof(value))) return -1;
        unsigned bit;
        if (!strcmp(key,"id") && strlen(value)<sizeof(request->id)) { bit=1; strcpy(request->id,value); }
        else if (!strcmp(key,"op") && strlen(value)<sizeof(request->op)) { bit=2; strcpy(request->op,value); }
        else if (!strcmp(key,"action") && strlen(value)<sizeof(request->action)) { bit=4; strcpy(request->action,value); }
        else if (!strcmp(key,"argument")) { bit=8; strcpy(request->argument,value); }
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
static int coordinates(const char *text, int *values) {
    int count=0;
    while (*text) {
        if (count==120 || (!isdigit((unsigned char)*text) && *text!='-')) return -1;
        char *end;
        errno=0;
        long value=strtol(text,&end,10);
        if (end==text || errno || value < -32767 || value > 32767 || (*end && *end!=',')) return -1;
        values[count++]=(int)value;
        text=end;
        if (*text==',') { ++text; if (!*text) return -1; }
    }
    return count;
}
static int build_command(const struct request *request, char *body, size_t size) {
    const char *action=request->action, *arg=request->argument, *value=NULL;
    if (!strcmp(action,"clean")) value="AutoClean";
    else if (!strcmp(action,"pause")) value="Pause";
    else if (!strcmp(action,"dock")) value="BackCharging";
    if (value) {
        if (*arg) return -1;
        snprintf(body,size,"{\"ProtocolVersion\":\"1.0\",\"WorkStatus\":\"%s\"}",value);
        return 0;
    }
    if (!strcmp(action,"fan") || !strcmp(action,"water")) {
        int fan=!strcmp(action,"fan");
        int valid=fan ? (!strcmp(arg,"Quiet") || !strcmp(arg,"Normal") || !strcmp(arg,"Strong")):
            (!strcmp(arg,"Low") || !strcmp(arg,"Default") || !strcmp(arg,"High") || !strcmp(arg,"Max"));
        if (!valid) return -1;
        snprintf(body,size,"{\"ProtocolVersion\":\"1.0\",\"%s\":\"%s\"}",fan?"FanStatus":"WaterLevel",arg);
        return 0;
    }
    int points[120], count=coordinates(arg,points);
    if (!strcmp(action,"goto") && count==2) {
        snprintf(body,size,"{\"ProtocolVersion\":\"1.0\",\"WorkStatus\":\"PlanningLocation\",\"goto_point\":[%d,%d]}",points[0],points[1]);
        return 0;
    }
    int xs[60], ys[60], n=0;
    if (!strcmp(action,"zone") && count>=4 && count<=20 && count%4==0) {
        for (int i=0;i<count;i+=4) {
            int x0=points[i], y0=points[i+1], x1=points[i+2], y1=points[i+3];
            if (abs(x1-x0)<6 || abs(y1-y0)<6) return -1;
            xs[n]=x0;ys[n++]=y0;xs[n]=x1;ys[n++]=y0;
            xs[n]=x1;ys[n++]=y1;xs[n]=x0;ys[n++]=y1;
        }
    } else if (!strcmp(action,"forbidden") && count>=0 && count%8==0) {
        n=count/2;
        for (int i=0;i<n;++i) { xs[i]=points[2*i];ys[i]=points[2*i+1]; }
        for (int i=0;i<n;i+=4)
            if (xs[i]!=xs[i+3] || xs[i+1]!=xs[i+2] || ys[i]!=ys[i+1] || ys[i+2]!=ys[i+3] ||
                abs(xs[i]-xs[i+1])<2 || abs(ys[i]-ys[i+3])<2) return -1;
    } else return -1;
    const char *prefix=!strcmp(action,"zone")?"planning_rect":"forbidden_zone";
    size_t used=(size_t)snprintf(body,size,"{\"ProtocolVersion\":\"1.0\"%s,\"%s_x\":[",
        !strcmp(action,"zone")?",\"WorkStatus\":\"PlanningRect\"":"",prefix);
    for (int axis=0;axis<2;++axis) {
        for (int i=0;i<n;++i) {
            if (used>=size) return -1;
            used+=(size_t)snprintf(body+used,size-used,"%s%d",i?",":"",axis?ys[i]:xs[i]);
        }
        if (used>=size) return -1;
        used+=(size_t)snprintf(body+used,size-used,axis?"]}":"],\"%s_y\":[",prefix);
    }
    return used<size?0:-1;
}
static void command(const struct request *request) {
    char body[2048];
    if (build_command(request,body,sizeof(body))) { error_reply(request->id,"unsupported_action_or_parameters"); return; }
    for (unsigned i=0; i<CACHE; ++i) {
        if (!strcmp(cache[i].id,request->id)) {
            if (strcmp(cache[i].action,request->action) || strcmp(cache[i].argument,request->argument)) error_reply(request->id,"request_id_conflict");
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
    memcpy(message.body,body,strlen(body));
    struct cached *saved=&cache[next_cache++%CACHE];
    strcpy(saved->id,request->id); strcpy(saved->action,request->action);
    strcpy(saved->argument,request->argument);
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
