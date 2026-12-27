"""Save weekly discovery leads, then verify approved official evidence once."""
import argparse
from contextlib import redirect_stdout
import os
import sys
import time

import fellowships_discovery
import fellowships_verify


WEEKLY_SECONDS = 240  # Leave 30 seconds before the scheduler's timeout.
DISCOVERY_SECONDS = 45


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir')
    parser.add_argument('--discovery-replay', help='Directory of local aggregator captures')
    parser.add_argument('--verification-replay', help='JSON file of local official page captures')
    parser.add_argument('--now', help='Fixed verification time in UTC (replay only)')
    args = parser.parse_args(argv)
    if bool(args.discovery_replay) != bool(args.verification_replay):
        parser.error('replay requires both discovery and verification captures')
    if args.now and not args.verification_replay:
        parser.error('--now requires replay')

    common = ['--data-dir', args.data_dir] if args.data_dir else []
    discovery, verification = common.copy(), common + ['--no-legacy-text']
    if args.discovery_replay:
        discovery += ['--replay', args.discovery_replay]
        verification += ['--replay', args.verification_replay]
    if args.now:
        verification += ['--now', args.now]

    start = time.monotonic()
    deadline = start + WEEKLY_SECONDS
    discovery_deadline = min(deadline, start + DISCOVERY_SECONDS)

    def bounded_fetch(fetch, url):
        try:
            with fellowships_verify.time_limit(discovery_deadline):
                return fetch(url)
        except fellowships_verify.DeadlineExpired as exc:
            raise TimeoutError('Weekly discovery deadline reached.') from exc

    with open(os.devnull, 'w', encoding='utf-8') as sink, redirect_stdout(sink):
        discovery_status = fellowships_discovery.main(discovery, bounded_fetch=bounded_fetch)
    if discovery_status == 2:
        return 2
    verification_status = fellowships_verify.main(verification, deadline=deadline)
    return verification_status or discovery_status


if __name__ == '__main__':
    sys.exit(main())
