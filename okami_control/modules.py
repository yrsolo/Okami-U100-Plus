"""Optional isolated UI worker discovery; no robot operations or credentials."""
import json
import threading
import time
from urllib.request import ProxyHandler, build_opener


class ModuleDirectory:
    def __init__(self, deep_port=8877):
        if not 1024 <= int(deep_port) <= 65535:
            raise ValueError('Invalid deep worker port')
        self.deep_origin = 'http://127.0.0.1:' + str(deep_port)
        self.opener = build_opener(ProxyHandler({}))
        self.lock = threading.Lock()
        self.next_probe = 0
        self.cached = None

    def snapshot(self):
        with self.lock:
            if self.cached is not None and time.monotonic() < self.next_probe:
                return self.cached
            deep = {'id': 'deep', 'available': False, 'reason': 'worker_not_running',
                    'ui_url': None, 'api_version': 1}
            try:
                with self.opener.open(self.deep_origin + '/api/module', timeout=.3) as response:
                    raw = response.read(8193)
                    if response.status != 200 or len(raw) > 8192:
                        raise ValueError('Invalid module response')
                manifest = json.loads(raw)
                if manifest.get('id') != 'deep' or manifest.get('api_version') != 1 or manifest.get('ready') is not True:
                    raise ValueError('Incompatible module')
                deep.update(available=True, reason=None, ui_url=self.deep_origin + '/',
                            version=str(manifest.get('version', 'development'))[:64])
            except (OSError, ValueError, AttributeError):
                pass
            self.cached = {'api_version': 1, 'modules': [
                {'id': 'classic', 'available': True, 'api_version': 1}, deep]}
            self.next_probe = time.monotonic()+2
            return self.cached
