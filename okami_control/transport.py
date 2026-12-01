"""One persistent, host-pinned SSH exec; no automatic command replay."""
import hashlib
import json
from pathlib import Path
import re
import secrets

from okami_ssh import ssh


class RobotSSH:
    def __init__(self, settings, agent, enable_commands=False):
        self.settings, self.agent = dict(settings), Path(agent)
        self.enable_commands = enable_commands
        self.client = self.channel = None

    def deploy(self):
        body = self.agent.read_bytes()
        manifest = json.loads(self.agent.with_suffix('.json').read_text())
        digest = hashlib.sha256(body).hexdigest()
        if manifest.get('testing') or manifest.get('sha256') != digest or not 0 < len(body) <= 2*1024*1024:
            raise ValueError('Нужна проверенная рабочая сборка ARM-помощника')
        if body[:5] != b'\x7fELF\x01' or int.from_bytes(body[18:20], 'little') != 40:
            raise ValueError('Помощник должен быть 32-битным ARM ELF')
        remote = '/root/okami-control/agent-' + digest[:20]
        md5 = hashlib.md5(body).hexdigest()
        # Own directory and marker; never overwrite an unrelated installation.
        setup = '''set -e
B=/bin/busybox
D=/root/okami-control
[ ! -L "$D" ]
if [ ! -e "$D" ]; then
 "$B" mkdir -m 700 "$D"
 printf 'okami-control-v1\\n' > "$D/.owner"
fi
[ -d "$D" ] && [ ! -L "$D/.owner" ] && [ "$("$B" cat "$D/.owner")" = okami-control-v1 ]
'''
        present = ssh.command(self.client, '/bin/sh -s', (setup +
            'if [ -f ' + remote + ' ] && [ ! -L ' + remote + ' ]; then "$B" md5sum ' + remote + '; fi\n').encode())
        if present.split()[:1] == [md5]:
            return remote
        pending = '/root/okami-control/pending-' + secrets.token_hex(12)
        command = ('umask 077; test ! -e ' + pending + ' && test ! -L ' + pending +
                   ' && /bin/busybox cat > ' + pending + ' && /bin/busybox md5sum ' + pending)
        stdin, stdout, stderr = self.client.exec_command(command, timeout=30)
        try:
            stdin.write(body)
            stdin.flush()
            stdin.channel.shutdown_write()
            result = stdout.read(512).decode()
            if stdout.channel.recv_exit_status() or result.split()[:1] != [md5]:
                raise RuntimeError('Робот не подтвердил контрольную сумму помощника')
        finally:
            stdout.channel.close()
        ssh.command(self.client, '/bin/busybox chmod 700 ' + pending +
                    ' && test ! -L ' + remote + ' && /bin/busybox mv ' + pending + ' ' + remote)
        return remote

    def connect(self):
        self.close()
        try:
            self.client = ssh.connect(self.settings, timeout=20)
            self.client.get_transport().set_keepalive(20)
            remote = self.deploy()
            self.channel = self.client.get_transport().open_session(timeout=20)
            self.channel.settimeout(20)
            self.channel.exec_command(remote + ' --stdio' + (' --allow-commands' if self.enable_commands else ''))
            self.reader = self.channel.makefile('rb')
            hello = self.read()
            if hello.get('event') != 'hello' or hello.get('protocol') != 1 or not re.fullmatch('[0-9a-f]{32}', hello.get('session', '')):
                raise RuntimeError('Помощник не подтвердил протокол')
            self.session = hello['session']
            return hello
        except BaseException:
            self.close()
            raise

    def read(self):
        line = self.reader.readline(8193)
        if not line.endswith(b'\n') or len(line) > 8192:
            raise ConnectionError('Связь с помощником прервана или ответ повреждён')
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError('Некорректный ответ помощника')
        return value

    def request(self, operation, *, request_id=None, action=None, argument=None):
        identifier = request_id or secrets.token_hex(16)
        value = {'id': identifier, 'op': operation}
        if action is not None:
            value['action'] = action
        if argument is not None:
            value['argument'] = argument
        self.channel.sendall(json.dumps(value, separators=(',', ':')).encode() + b'\n')
        response = self.read()
        if response.get('id') != identifier:
            raise RuntimeError('Идентификатор ответа не совпал с запросом')
        return response

    def close(self):
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        if self.client is not None:
            self.client.close()
            self.client = None
