"""GitHub Actions 里跑：探台服官网新版本公告，结果写进 notice.json（内容有变化才提交）。"""
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import version_preview as vp  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "notice.json"
KEEPALIVE = timedelta(days=25)  # 公开仓库 60 天没提交会停掉定时任务，25 天内至少提交一次


async def main() -> int:
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    state_file = Path("/tmp/vp_state.json")
    state_file.write_text(json.dumps({"last_id": int(sys.argv[1]) if len(sys.argv) > 1 else (old.get("last_id") or vp.SEED_ID),
                                      "notice": old.get("notice")}), encoding="utf-8")
    p = vp.VersionPreview(state_file)  # 不做繁简转换，插件读到后自己转
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36"}
    async with httpx.AsyncClient(headers=ua, timeout=15) as c:
        ok = await p._probe(c, [])
    for nid, code, title in p.seen:
        print(f"  {nid}: {code} {title or '（不是公告页）'}")
    if not ok:
        print("官网连不上或返回 403", file=sys.stderr)
        return 1
    new = {"last_id": p.state["last_id"], "notice": vp._ser(p.state.get("notice"))}
    now = datetime.now(timezone.utc)
    beat = old.get("heartbeat")
    stale = not beat or now.timestamp() - float(beat) > KEEPALIVE.total_seconds()
    if new["last_id"] == old.get("last_id") and new["notice"] == old.get("notice") and not stale:
        print("没有变化")
        return 0
    new["heartbeat"] = int(now.timestamp()) if stale else beat
    new["updated_at"] = int(now.timestamp())
    OUT.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")
    n = p.state.get("notice") or {}
    print(f"已更新：编号 {new['last_id']}，{n.get('title') or '无版本公告'}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
