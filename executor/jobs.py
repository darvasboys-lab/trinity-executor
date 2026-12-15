"""Phase 03 maintenance commands; scheduling/install deferred until deployment."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .account_store import AccountStore
from .dhan import refresh_token,DhanError
from .instruments import refresh_master


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job',choices=('refresh-tokens','refresh-master'))
    parser.add_argument('--root',type=Path,default=Path.home()/'Trinity'/'executor')
    args=parser.parse_args()
    if args.job=='refresh-master':
        from .paths import private_directory
        private_directory(args.root)
        private_directory(args.root/'data')
        count=refresh_master(args.root/'data'/'scrip_master.csv')
        print(f'Instrument master updated: {count} symbols')
        return
    def refresh(user):
        try:
            store=AccountStore(args.root,user)
            if not store.has_credentials():
                print(f'{user}: not configured')
                return True
            refresh_token(store)
            print(f'{user}: token refreshed and connection verified')
            return True
        except DhanError as exc:
            print(f'{user}: {exc.code}' + (f' ({exc.broker_code})' if exc.broker_code else ''))
        except Exception:
            print(f'{user}: private settings or token maintenance failed')
        return False
    # Same maintenance job, two bounded independent account tasks.
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(refresh,('udit','aman')))
    if not all(results):
        raise SystemExit(1)


if __name__=='__main__':
    main()
