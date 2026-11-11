import argparse
import json
from pathlib import Path
import webbrowser

from okami_ssh.config import load
from .controller import Controller
from .map_stream import MapStream
from .server import create_server


def main():
    parser = argparse.ArgumentParser(description='Okami U100+ desktop map and diagnostics')
    parser.add_argument('--config', type=Path, default=Path('.local/config.json'))
    parser.add_argument('--agent', type=Path, default=Path('.local/agent/okami-agent'))
    parser.add_argument('--database', type=Path, default=Path('.local/control.sqlite3'))
    parser.add_argument('--map-capture', type=Path, help='Optional private capture of the last known map')
    parser.add_argument('--map-recording', type=Path, help='Record validated live map frames privately, up to 64 MiB')
    parser.add_argument('--port', type=int, default=8876)
    parser.add_argument('--deep-port', type=int, default=8877, help='Optional independent deep-module HTTP worker')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--no-connect', action='store_true')
    parser.add_argument('--enable-commands', action='store_true', help='Enable cleaning and map commands')
    parser.add_argument('--enable-spatial-commands', action='store_true',
                        help='Enable map commands during coordinate verification')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('Port must be 1024–65535')
    settings = load(args.config, require_setup=False)
    controller = Controller(settings, args.agent, args.database, args.enable_commands,
                            map_stream=MapStream(settings['robot_host'], args.map_recording),
                            enable_spatial=args.enable_commands or args.enable_spatial_commands)
    if args.map_capture:
        controller.maps.load_capture(args.map_capture)
    server = create_server(controller, args.port, args.deep_port)
    url = 'http://127.0.0.1:' + str(server.server_port)
    print(json.dumps({'url': url, 'commands_enabled': args.enable_commands}), flush=True)
    if not args.no_connect:
        controller.connect()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        controller.close()


if __name__ == '__main__':
    main()
