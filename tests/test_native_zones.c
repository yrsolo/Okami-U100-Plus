#define main agent_main
#include "../native/okami-agent.c"
#undef main
#include <assert.h>

int main(void) {
    struct request req = {0};
    char body[2048];
    strcpy(req.action, "zone");
    strcpy(req.argument, "1,2,11,12,20,30,40,50");
    assert(build_command(&req, body, sizeof(body)) == 0);
    assert(strstr(body, "\"planning_rect_x\":[1,11,11,1,20,40,40,20]") != NULL);
    assert(strstr(body, "\"planning_rect_y\":[2,2,12,12,30,30,50,50]") != NULL);
    strcpy(req.argument, "1,2,11,12,20,30,21,50");
    assert(build_command(&req, body, sizeof(body)) != 0);
    return 0;
}
