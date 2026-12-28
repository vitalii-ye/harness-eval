import argparse
import json

import storage
from warehouse import stock


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database")
    commands = parser.add_subparsers(dest="command", required=True)
    lookup = commands.add_parser("stock")
    lookup.add_argument("sku")
    args = parser.parse_args()
    db = storage.connect(args.database)
    try:
        print(json.dumps({"stock": stock(db, args.sku)}))
    finally:
        db.close()


if __name__ == "__main__":
    main()
