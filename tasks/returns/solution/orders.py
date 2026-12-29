import argparse
import json
import sqlite3

import storage
from returns_service import accept
from warehouse import stock


def fail(code):
    print(json.dumps({"error": code}))
    return 2


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SystemExit(fail("invalid_arguments"))


def main():
    parser = Parser()
    parser.add_argument("database")
    commands = parser.add_subparsers(dest="command", required=True)
    lookup = commands.add_parser("stock")
    lookup.add_argument("sku")
    ret = commands.add_parser("return")
    for key in ("request", "order", "sku", "qty"):
        ret.add_argument(key)
    args = parser.parse_args()
    try:
        return run(args)
    except sqlite3.Error:
        return fail("database_error")


def run(args):
    db = storage.connect(args.database)
    try:
        if args.command == "return":
            try:
                quantity = int(args.qty) if args.qty.isdecimal() else 0
                print(json.dumps(accept(db, args.request, args.order, args.sku, quantity)))
            except ValueError as exc:
                return fail(str(exc))
            return 0
        print(json.dumps({"stock": stock(db, args.sku)}))
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
