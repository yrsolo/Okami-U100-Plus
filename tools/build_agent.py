"""Build the small static ARMv7 bridge using an ARM hard-float GCC toolchain."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--compiler', default=os.environ.get('CC', 'arm-linux-gnueabihf-gcc'))
parser.add_argument('--toolchain-root', type=Path)
parser.add_argument('--testing', action='store_true')
args = parser.parse_args()
if os.name == 'nt':
    script = Path(__file__).resolve()
    guest = '/mnt/' + script.drive[0].lower() + str(script)[2:].replace('\\', '/')
    raise SystemExit(subprocess.call(['wsl', '-d', 'Ubuntu', '--', 'python3', guest, *sys.argv[1:]]))
output = ROOT / '.local/agent'
output.mkdir(parents=True, exist_ok=True)
target = output / ('okami-agent-test' if args.testing else 'okami-agent')
command = [args.compiler, '-std=c11', '-Os', '-static', '-march=armv7-a', '-mfpu=vfpv3-d16',
           '-mfloat-abi=hard', '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
           '-Wl,--build-id=none', '-s', '-Wall', '-Wextra', '-Werror',
           str(ROOT / 'native/okami-agent.c'), '-o', str(target)]
environment = os.environ.copy()
if args.toolchain_root:
    base = args.toolchain_root.resolve()
    environment['LD_LIBRARY_PATH'] = str(base / 'usr/lib/x86_64-linux-gnu')
    environment['PATH'] = str(base / 'usr/bin') + ':' + environment['PATH']
    command[1:1] = ['--sysroot=' + str(base / 'usr/arm-linux-gnueabihf')]
if args.testing:
    command.insert(1, '-DOKAMI_TESTING=1')
subprocess.run(command, env=environment, check=True)
version = subprocess.check_output([args.compiler, '--version'], env=environment, text=True).splitlines()[0]
manifest = {'version': '0.3.0', 'testing': args.testing, 'architecture': 'armv7 hard-float',
            'static': True, 'file': target.name, 'bytes': target.stat().st_size,
            'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
            'source_sha256': hashlib.sha256((ROOT / 'native/okami-agent.c').read_bytes()).hexdigest(),
            'compiler': version}
(target.with_suffix('.json')).write_text(json.dumps(manifest, indent=2) + '\n')
print(json.dumps(manifest, indent=2))
