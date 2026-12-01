#define _GNU_SOURCE
#include <sys/types.h>
#include <sys/ipc.h>
#include <sys/msg.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>

struct message { long type; char body[32]; };
int main(void) {
    int q = msgget(IPC_PRIVATE, IPC_CREAT | 0600);
    if (q < 0) { perror("msgget"); return 1; }
    struct message send = { .type = 7, .body = "test" }, received = {0};
    if (msgsnd(q, &send, 5, 0)) { perror("msgsnd"); msgctl(q, IPC_RMID, NULL); return 1; }
    errno = 0;
    ssize_t result = msgrcv(q, &received, sizeof(received.body), 0, IPC_NOWAIT | MSG_COPY);
    int error = errno;
    struct msqid_ds meta;
    if (msgctl(q, IPC_STAT, &meta)) { perror("msgctl"); msgctl(q, IPC_RMID, NULL); return 1; }
    int valid = result == 5 && received.type == 7 && !memcmp(received.body, "test", 5) && meta.msg_qnum == 1;
    printf("{\"copy_supported\":%s,\"result\":%ld,\"errno\":%d,\"remaining\":%lu}\n",valid?"true":"false",(long)result,error,(unsigned long)meta.msg_qnum);
    msgctl(q, IPC_RMID, NULL);
    return valid ? 0 : 2;
}
