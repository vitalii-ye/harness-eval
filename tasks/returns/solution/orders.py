import argparse
import json

import storage
from returns_service import accept
from warehouse import stock


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database")
    commands = parser.add_subparsers(dest="command", required=True)
    lookup = commands.add_parser("stock")
    lookup.add_argument("sku")
    ret = commands.add_parser("return")
    for key in ("request", "order", "sku", "qty"):
        ret.add_argument(key)
    args = parser.parse_args()
    db = storage.connect(args.database)
    try:
        if args.command == "return":
            try:
                quantity = int(args.qty) if args.qty.isdecimal() else 0
                print(json.dumps(accept(db, args.request, args.order, args.sku, quantity)))
            except ValueError as exc:
                print(json.dumps({"error": str(exc)}))
                return 2
            return 0
        print(json.dumps({"stock": stock(db, args.sku)}))
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
