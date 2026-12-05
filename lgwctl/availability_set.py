"""Manual Zen snapshot through the local authenticated socket."""
import json
import os
import socket
import sys
from lgwd.availability_socket import PATH


def run(subscription, available, *, env=None):
    if os.geteuid() != 0:
        print('availability-set 需要 root 權限', file=sys.stderr)
        return 1
    path = (os.environ if env is None else env).get('LGWD_AVAILABILITY_SOCKET', PATH)
    request = {'op': 'commit', 'subscription': subscription, 'source': 'manual', 'available': available}
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(3)
            conn.connect(path)
            conn.sendall(json.dumps(request).encode() + b'\n')
            with conn.makefile('rb') as stream:
                result = json.loads(stream.readline(8193))
        if result.get('ok') is True:
            print(json.dumps(result, ensure_ascii=False))
            return 0
        print('availability-set 失敗: ' + str(result.get('error', 'internal')), file=sys.stderr)
    except (OSError, ValueError, TypeError):
        print('availability-set 失敗: internal', file=sys.stderr)
    return 1
