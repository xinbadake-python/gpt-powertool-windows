import base64
import json
import shutil
import sqlite3
import struct
import tempfile
import unittest
import zlib
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from powertool.account import Account
from powertool.desktop import launch_args
from powertool.native import normalize_windows
from powertool.theme import build


class ReleaseTests(unittest.TestCase):
    def test_quota_windows_use_native_duration_and_leave_missing_empty(self):
        given={"rateLimitsByLimitId":{"codex":{"primary":{"windowDurationMins":10080,
                 "usedPercent":32,"resetsAt":1800000000},"secondary":None}}}
        self.assertEqual(normalize_windows(given)[0], {"7d":{"used":32,"remaining":68,"reset":1800000000}})

    def test_two_capacity_windows_and_first_login_boundary(self):
        start=1796212800
        end5,end7=start+18000,start+604800
        def quota(at, used5, used7):
            return {"observed":at, "plan":"team", "windows":{
                "5h":{"used":used5,"remaining":100-used5,"reset":end5},
                "7d":{"used":used7,"remaining":100-used7,"reset":end7}}}
        def timestamp(offset):
            return datetime.fromtimestamp(start+offset,timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as temp:
            home=Path(temp)/"home"; home.mkdir()
            data=Path(temp)/"tool"
            with closing(sqlite3.connect(home/"state_5.sqlite")) as db:
                db.execute("CREATE TABLE threads (id TEXT, updated_at INTEGER)")
                db.commit()
            runs=home/"sessions";runs.mkdir()
            owner="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
            events=[("session_meta", -10, {"id":owner,"thread_source":"user"}),
                    ("turn_context", -4, {"turn_id":"t","model":"gpt-6.2-sol","service_tier":"default"}),
                    ("token_usage_record",-2,{"turn_id":"t","thread_id":owner,"response_id":"before",
                      "usage":{"input_tokens":9000000,"total_tokens":9000000}}),
                    ("token_usage_record",2,{"turn_id":"t","thread_id":owner,"response_id":"after",
                      "usage":{"input_tokens":1000000,"output_tokens":1000,"total_tokens":1001000}})]
            (runs/f"rollout-2026-12-02T12-00-00-{owner}.jsonl").write_text(
                "".join(json.dumps({"type":t,"timestamp":timestamp(o),"payload":d})+"\n" for t,o,d in events),encoding="utf-8")
            a=Account(home,data)
            with patch("powertool.account.native.query",side_effect=[
                (quota(start,0,0),"fixture@invalid.test"),(quota(start+6,20,10),"fixture@invalid.test"),
                (quota(start+8,20,10),"other@invalid.test")]),patch("powertool.account.time.time",return_value=start+9):
                first=a.snapshot(True)
                self.assertEqual(len(first["windows"]),2)
                full=a.snapshot(True)
                f,w=full["windows"]
                self.assertEqual(f["capacity"]["span"],20)
                self.assertEqual(w["capacity"]["span"],10)
                self.assertAlmostEqual(f["capacity"]["fullTokens"],5005000)
                self.assertAlmostEqual(w["capacity"]["fullTokens"],10010000)
                self.assertGreater(f["capacity"]["fullUsd"],0)
                self.assertNotIn("fixture@",(data/"quota.json").read_text(encoding="utf-8"))
                changed=a.snapshot(True)
                self.assertTrue(all(row["capacity"]["status"]=="insufficient" for row in changed["windows"]))
                self.assertEqual(a.state["from"],start+8)

    def test_launcher_port_is_only_loopback(self):
        self.assertEqual(launch_args(Path("separate-profile"),41770),[
            "--user-data-dir=separate-profile","--remote-debugging-address=127.0.0.1","--remote-debugging-port=41770"])

    @unittest.skipUnless(shutil.which("node"),"Node.js is required to build themes")
    def test_background_build_switch_and_invalid_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); data=root/"data"
            default=build(data)
            other=root/"other.png"
            def chunk(k,v):
                return struct.pack(">I",len(v))+k+v+struct.pack(">I",zlib.crc32(k+v)&0xffffffff)
            other.write_bytes(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",600,400,8,2,0,0,0))
                    +chunk(b"IDAT",zlib.compress((b"\0"+b"\x18\x2e\x44"*600)*400))+chunk(b"IEND",b""))
            changed=build(data,other)
            self.assertNotEqual(default,changed)
            self.assertIn(base64.b64encode(other.read_bytes()).decode(),changed)
            fake=root/"bad.png";fake.write_text("not an image",encoding="utf-8")
            with self.assertRaises(ValueError):
                build(data,fake)
            self.assertEqual(list(data.iterdir()),[])


if __name__=="__main__":
    unittest.main()
