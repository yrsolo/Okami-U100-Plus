#define main agent_main
#include "../native/okami-agent.c"
#undef main
#include <assert.h>

int main(void) {
    int id=msgget(IPC_PRIVATE, IPC_CREAT | 0600);
    assert(id>=0);
    struct { long type; char data[8]; } message={.type=7,.data="test"};
    assert(msgsnd(id,&message,5,0)==0);
    printf("{\"test_id\":%d,\"queues\":[",id);
    int count=queues_json();
    printf("],\"count\":%d}\n",count);
    struct msqid_ds info;
    assert(msgctl(id,IPC_STAT,&info)==0 && info.msg_qnum==1);
    assert(msgctl(id,IPC_RMID,NULL)==0);
    return 0;
}
