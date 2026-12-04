"""One Windows entry point, plus non-interactive verification commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import sys
import time

from . import VERSION
from .account import Account
from .native import active_home
from .reply_labels import PanelHost
from .storage import app_data, read_json, write_json


def bind(home, data):
    key = data / "instance.json"
    saved = read_json(key, {})
    if saved and saved["home"] != str(home):
        raise ValueError("This GPT PowerTool data folder belongs to another Codex home. Choose a new --data folder.")
    if not saved:
        write_json(key, {"home": str(home)})


def completed_turn_check(account, since):
    """Re-run the real completion scheduler with a bounded native-history cursor."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        host = PanelHost({"home": str(account.home), "data": account.data, "account": account},pool)
        host.turn_watermark = int(since)
        until = time.monotonic()+30
        while time.monotonic()<until:
            host.finish_jobs()
            host.schedule_account(time.monotonic())
            if host.account_data:
                reply = host.account_data[1]
                if reply.get("refreshKind") != "auto":
                    raise RuntimeError(reply.get("error") or "The official quota did not refresh.")
                return {k: v for k,v in reply.items() if k not in ("_events","usage")}
            if host.account_error:
                raise RuntimeError(host.account_error)
            if host.auto_refresh_error:
                raise RuntimeError(host.auto_refresh_error)
            time.sleep(.2)
    raise TimeoutError("No eligible completed desktop turn reached the auto-refresh scheduler.")

def main(argv=None):
    parser = argparse.ArgumentParser(prog="GPT PowerTool")
    parser.add_argument("--version", action="version", version=f"GPT PowerTool {VERSION}")
    parser.add_argument("--home", help="Native Codex home (default: CODEX_HOME, then ~/.codex)")
    parser.add_argument("--data", help="Dedicated companion data folder")
    parser.add_argument("--codex-exe", help="Path to the official Codex CLI codex.exe")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--probe", action="store_true", help="Read and estimate the current quota without opening a desktop window")
    modes.add_argument("--verify-turn-since", help="Exercise auto-refresh from a real completed local turn after this ISO timestamp")
    args=parser.parse_args(argv)
    data,home=app_data(args.data),active_home(args.home)
    try:
        bind(home,data)
        account=Account(home,data,args.codex_exe)
        if args.probe:
            value=account.snapshot(refresh=True)
            print(json.dumps(value,ensure_ascii=False))
            return 1 if value["error"] else 0
        if args.verify_turn_since:
            since=datetime.fromisoformat(args.verify_turn_since.replace("Z","+00:00")).timestamp()
            print(json.dumps(completed_turn_check(account,since),ensure_ascii=False))
            return 0
        from .gui import run
        from .runtime_lock import runtime_lock
        with runtime_lock():
            run(account)
        return 0
    except (ValueError,OSError,RuntimeError,KeyError) as exc:
        print(f"GPT PowerTool: {exc}",file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
