"""台服官网（nikke.hotcool.tw）的版本更新公告 → 「下个版本」预告。

台服官网一般在更新前 3 天左右发出完整的版本公告：
- 12/3 的那次更新：公告 News_detail-251，11/30 发出；
- 12/31 的那次更新：公告 News_detail-255，12/28 发出。
官方论坛（blablalink 板块 43）要到更新当天才有内容，所以预告从官网这里取。

公告编号是连续的，不存在的编号会返回 302。发现新公告用两种办法：
1. 官方论坛的【版本更新維護告知】正文里带有「更新資訊：https://nikke.hotcool.tw/News_detail-N」，直接拿 N；
2. 每次从上次记下的编号往后试 +1 到 +PROBE_AHEAD。
公告里的时间是 UTC+9，这里统一换成上海时间（UTC+8）。
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from typing import Any, Callable

CN_TZ = timezone(timedelta(hours=8))
NOTICE_URL = "https://nikke.hotcool.tw/News_detail-{}"
LINK_RE = re.compile(r"nikke\.hotcool\.tw/News_detail-(\d+)")
SEED_ID = 255           # 已知的最新版本公告编号（12/31 更新），没有状态文件时从这里开始
PROBE_AHEAD = 4         # 每次往后试几个编号
KEEP_AFTER_HOURS = 24   # 维护结束后再显示多久（之后由官方日历接手）
MIRROR_FILE = "notice.json"             # 镜像仓库里的数据文件
MIRROR_MAX_AGE = timedelta(hours=3)     # 镜像超过这么久没成功跑过，就改走直连 / 代理

_TS = (
    r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日\s*"
    r"(?:(\d{1,2}):(\d{2})(?::\d{2})?|更新維護結束後|更新维护结束后)"
)
_SPAN_RE = re.compile(_TS + r"\s*[～~\-–—至]\s*" + r"(?:(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日\s*)?(\d{1,2}):(\d{2})")
_MAINT_RE = re.compile(
    r"維護時間\s*[:：]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*[～~\-–—]\s*"
    r"(?:(\d{4})年(\d{1,2})月(\d{1,2})日\s*)?(\d{1,2}):(\d{2})(?::\d{2})?\s*[（(]?\s*UTC\s*([+-]\d{1,2})"
)
_TZ_RE = re.compile(r"UTC\s*([+-]\d{1,2})")


def _tz(text: str) -> timezone:
    m = _TZ_RE.search(text or "")
    return timezone(timedelta(hours=int(m.group(1)))) if m else timezone(timedelta(hours=9))


def _plain(html: str) -> list[str]:
    s = re.sub(r"<script.*?</script>|<style.*?</style>", "", html or "", flags=re.S | re.I)
    s = re.sub(r"<\s*br\s*/?>|</\s*(?:p|div|li|h\d)\s*>", "\n", s, flags=re.I)
    s = unescape(re.sub(r"<[^>]+>", "\n", s))
    return [ln.strip() for ln in s.split("\n") if ln.strip()]


def notice_title(html: str) -> str:
    """官网公告页的标题；不是公告页（跳转页、空模板、拦截页）返回空串。"""
    lines = _plain(html)
    try:
        i = lines.index("BACK")
    except ValueError:
        return ""
    if i + 2 >= len(lines) or not re.match(r"^\d{4}\.\d{2}\.\d{2}$", lines[i + 2]):
        return ""  # 真公告的标题下一行是发布日期「2026.12.28」
    return lines[i + 1]


def parse_notice(html: str, t2s: Callable[[str], str] = lambda x: x) -> dict[str, Any] | None:
    """解析一篇官网公告；不是版本更新公告时返回 None。时间都是上海时间。"""
    lines = _plain(html)
    try:
        i = lines.index("BACK")
    except ValueError:
        return None
    title = lines[i + 1] if i + 1 < len(lines) else ""
    if "版本更新公告" not in title:
        return None
    end_i = next((k for k in range(i, len(lines)) if lines[k].startswith("感謝您的支持")), len(lines))
    body = lines[i + 2:end_i]
    text = "\n".join(body)

    maint_start = maint_end = None
    m = _MAINT_RE.search(text)
    if m:
        y, mo, d, h, mi, y2, mo2, d2, h2, mi2, off = m.groups()
        tz = timezone(timedelta(hours=int(off)))
        maint_start = datetime(int(y), int(mo), int(d), int(h), int(mi), tzinfo=tz).astimezone(CN_TZ)
        maint_end = datetime(
            int(y2 or y), int(mo2 or mo), int(d2 or d), int(h2), int(mi2), tzinfo=tz
        ).astimezone(CN_TZ)

    def span(line: str) -> tuple[datetime | None, datetime | None]:
        sm = _SPAN_RE.search(line)
        if not sm:
            return None, None
        y, mo, d, h, mi, y2, mo2, d2, h2, mi2 = sm.groups()
        tz = _tz(line)
        start = (
            datetime(int(y), int(mo), int(d), int(h), int(mi), tzinfo=tz).astimezone(CN_TZ)
            if h else maint_end
        )
        end = datetime(
            int(y2 or y), int(mo2 or mo), int(d2 or d), int(h2), int(mi2), tzinfo=tz
        ).astimezone(CN_TZ)
        return start, end

    major = 0
    major_title = ""
    new_chars: list[dict[str, Any]] = []
    reruns: list[dict[str, Any]] = []
    skins: list[str] = []
    story: dict[str, Any] | None = None
    current: dict[str, Any] | None = None
    for k, ln in enumerate(body):
        mm = re.match(r"^(\d{1,2})\.\s*(\S.*)$", ln)
        if mm and not re.match(r"^\d+\.\d", ln):
            major, major_title = int(mm.group(1)), mm.group(2)
            current = None
            continue
        if ln.rstrip(".").isdigit() and k + 1 < len(body):
            # 「1.」和「全新妮姬」被拆成两行的情况
            major, major_title = int(ln.rstrip(".")), body[k + 1]
            current = None
            continue
        cm = re.match(r"^\d+\.\d+\s*SSR\s*妮姬\s*【([^】]{1,40})】", ln)
        if cm and ("全新" in major_title or "復刻" in major_title or "复刻" in major_title):
            current = {"name": t2s(cm.group(1)), "start": None, "end": None}
            (new_chars if "全新" in major_title else reruns).append(current)
            continue
        if current is not None and current["start"] is None and "招募" in ln and "時間" in ln:
            current["start"], current["end"] = span(ln)
            continue
        sk = re.match(r"^\d+\.\d+\s*限定時裝\s*[:：]\s*(.+)$", ln)
        if sk and "全新" in major_title:
            skins.append(re.sub(r"\s+", " ", t2s(sk.group(1))).strip())
            continue
        st = re.match(r"^\d+\.\d+\s*全新(?:全語音)?劇情活動\s*[:：]\s*(.+)$", ln)
        if st and story is None:
            story = {"name": t2s(st.group(1).strip()), "start": None, "end": None}
            for nxt in body[k + 1:k + 15]:
                if "活動時間" in nxt:
                    story["start"], story["end"] = span(nxt)
                    break
    published = None
    if i + 2 < len(lines):
        pm = re.match(r"^(\d{4})\.(\d{2})\.(\d{2})$", lines[i + 2])
        if pm:
            published = datetime(*map(int, pm.groups()), tzinfo=CN_TZ)
    return {
        "title": t2s(title),
        "published": published,
        "maint_start": maint_start,
        "maint_end": maint_end,
        "new": new_chars,
        "rerun": reruns,
        "skins": skins,
        "story": story,
    }


def _ser(v: Any) -> Any:
    if isinstance(v, datetime):
        return {"__ts__": int(v.timestamp())}  # 时间戳，不依赖 isoformat 的格式
    if isinstance(v, dict):
        return {k: _ser(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_ser(x) for x in v]
    return v


def _de(v: Any) -> Any:
    if isinstance(v, dict):
        if set(v) == {"__ts__"}:
            return datetime.fromtimestamp(int(v["__ts__"]), CN_TZ)
        if set(v) == {"__dt__"}:  # 旧格式
            return datetime.fromisoformat(v["__dt__"])
        return {k: _de(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_de(x) for x in v]
    return v


def _t2s_deep(v: Any, t2s: Callable[[str], str]) -> Any:
    if isinstance(v, str):
        return t2s(v)
    if isinstance(v, dict):
        return {k: _t2s_deep(x, t2s) for k, x in v.items()}
    if isinstance(v, list):
        return [_t2s_deep(x, t2s) for x in v]
    return v


def _proxy_client(proxy: str) -> Any:
    """代理用的独立客户端；http:// 直接可用，socks5:// 需要装 httpx[socks]。"""
    try:
        import httpx
    except ImportError:
        return None
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36"}
    for kw in ("proxy", "proxies"):  # httpx 0.26 起叫 proxy，之前叫 proxies
        try:
            return httpx.AsyncClient(**{kw: proxy}, headers=ua, timeout=15)
        except TypeError:
            continue
        except Exception:
            return None
    return None


class VersionPreview:
    """记住最后一篇公告的编号；每次刷新只往后探几个编号，单次最多请求 PROBE_AHEAD + 1 次。"""

    def __init__(self, state_path: Path, t2s: Callable[[str], str] = lambda x: x):
        self.path = Path(state_path)
        self.t2s = t2s
        self.state: dict[str, Any] = {"last_id": SEED_ID, "notice": None, "checked": 0}
        self.seen: list[tuple[int, int, str]] = []  # 本次探测过的（编号, 状态码, 标题），方便排查
        try:
            self.state.update(_de(json.loads(self.path.read_text(encoding="utf-8"))))
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.path.write_text(json.dumps(_ser(self.state), ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    async def refresh(
        self,
        client: Any,
        hint_texts: list[str] | None = None,
        min_gap: float = 1800,
        mirror_repo: str = "",
        proxy: str = "",
    ) -> str:
        """按「GitHub 镜像 → 直连官网 → 代理」依次尝试，前一种可用就不再往下走。

        client 是插件自己的 httpx.AsyncClient；hint_texts 是官方论坛帖子的正文，
        用来拿公告编号和维护时间。返回这次用的来源：mirror / direct / proxy / mirror-stale / none / skip。
        """
        if time.time() - float(self.state.get("checked") or 0) < min_gap:
            return "skip"
        source = "none"
        if mirror_repo and await self._from_mirror(client, mirror_repo):
            source = "mirror"
        elif await self._probe(client, hint_texts):
            source = "direct"
        elif proxy:
            pc = _proxy_client(proxy)
            if pc is not None:
                try:
                    if await self._probe(pc, hint_texts):
                        source = "proxy"
                finally:
                    await pc.aclose()
        if source == "none" and self.state.get("mirror_last_ok"):
            source = "mirror-stale"  # 镜像数据读到了，但 Actions 超过 3 小时没成功跑过，直连 / 代理也不通
        self._fill_maint(hint_texts)
        self.state["checked"] = time.time()
        self.state["source"] = source
        self._save()
        return source

    async def _mirror_get(self, client: Any, repo: str, branch: str, path: str) -> Any:
        """读镜像仓库里的文件：先 raw.githubusercontent.com，再 jsDelivr。

        不走 api.github.com：容器的出口是共享云 IP，匿名额度经常被别人用光（403 rate limit）。
        raw 有约 5 分钟缓存，jsDelivr 对分支最长缓存 12 小时，所以 jsDelivr 只当兜底。
        """
        urls = (
            f"https://raw.githubusercontent.com/{repo}/{branch}/{path}",
            f"https://cdn.jsdelivr.net/gh/{repo}@{branch}/{path}",
        )
        for url in urls:
            try:
                r = await client.get(url, timeout=10)
                if r.status_code == 200:
                    return json.loads(r.text)
            except Exception:
                continue
        return None

    async def _from_mirror(self, client: Any, repo: str) -> bool:
        """读 GitHub 镜像。能读到 notice.json 就先用上；返回值表示镜像是否健康。

        健康 = status 分支的 last_ok 在 MIRROR_MAX_AGE 以内（Actions 每次成功运行都会强推这个分支）。
        不健康时 refresh 会再试直连 / 代理补一次，但已经读到的镜像数据照样保留。
        """
        data = await self._mirror_get(client, repo, "main", MIRROR_FILE)
        if not isinstance(data, dict):
            return False
        data = _de(data)
        if data.get("last_id"):
            self.state["last_id"] = int(data["last_id"])  # 以镜像为准，不取 max，镜像纠错后本地也跟着改
        n = data.get("notice")
        if n:
            self.state["notice"] = _t2s_deep(n, self.t2s)
        status = await self._mirror_get(client, repo, "status", "status.json")
        try:
            last_ok = float((status or {}).get("last_ok") or 0)
        except (TypeError, ValueError):
            last_ok = 0
        self.state["mirror_last_ok"] = last_ok
        return time.time() - last_ok <= MIRROR_MAX_AGE.total_seconds()

    async def _probe(self, client: Any, hint_texts: list[str] | None) -> bool:
        """直接探官网编号。连不上或被 403 拦掉返回 False。"""
        last = int(self.state.get("last_id") or SEED_ID)
        ids: set[int] = set()
        for t in hint_texts or []:
            ids.update(int(x) for x in LINK_RE.findall(t or ""))
        candidates = sorted({*(i for i in ids if i >= last), *range(last + 1, last + 1 + PROBE_AHEAD)})
        if last not in candidates:
            candidates = [last, *candidates]  # 当前公告也重新读一次：维护时间可能改
        miss = 0
        for nid in candidates:
            try:
                r = await client.get(NOTICE_URL.format(nid), follow_redirects=False, timeout=10)
            except Exception:
                return False
            if r.status_code == 403:
                return False
            title = notice_title(r.text) if r.status_code == 200 else ""
            self.seen.append((nid, r.status_code, title))
            if not title:
                # 302 跳到列表页，或者 200 但不是公告页（有的地区对不存在的编号也回 200）
                miss += 1
                if miss >= 2 and nid not in ids:
                    break
                continue
            miss = 0
            self.state["last_id"] = max(nid, int(self.state.get("last_id") or 0))
            notice = parse_notice(r.text, self.t2s)
            if notice:
                notice["id"] = nid
                self.state["notice"] = notice
        return True

    def _fill_maint(self, hint_texts: list[str] | None) -> None:
        """官网公告没写维护时间时，用论坛【版本更新維護告知】帖里的（那边是 UTC+8）。"""
        n = self.state.get("notice")
        if not n or n.get("maint_start") is not None:
            return
        for t in hint_texts or []:
            if f"News_detail-{n.get('id')}" not in t:
                continue
            m = _MAINT_RE.search(t)
            if m:
                y, mo, d, h, mi, y2, mo2, d2, h2, mi2, off = m.groups()
                tz = timezone(timedelta(hours=int(off)))
                n["maint_start"] = datetime(int(y), int(mo), int(d), int(h), int(mi), tzinfo=tz).astimezone(CN_TZ)
                n["maint_end"] = datetime(
                    int(y2 or y), int(mo2 or mo), int(d2 or d), int(h2), int(mi2), tzinfo=tz
                ).astimezone(CN_TZ)
                return

    def current(self, now: datetime | None = None) -> dict[str, Any] | None:
        """还没更新、或者刚更新完 KEEP_AFTER_HOURS 小时内的版本公告；否则 None。"""
        n = self.state.get("notice")
        if not n:
            return None
        now = now or datetime.now(CN_TZ)
        anchor = n.get("maint_end") or n.get("maint_start")
        if anchor is None:
            pub = n.get("published")
            return n if pub and now - pub < timedelta(days=5) else None
        return n if now < anchor + timedelta(hours=KEEP_AFTER_HOURS) else None


def md(dt: datetime) -> str:
    return f"{dt.month}/{dt.day} {dt:%H:%M}"


def preview_rows(n: dict[str, Any], now: datetime, skip_names: set[str] | None = None) -> list[dict[str, str]]:
    """拼成卡片的行：[{tag, text, when}]，时间已经是上海时间。"""
    skip = skip_names or set()
    rows: list[dict[str, str]] = []
    ms, me = n.get("maint_start"), n.get("maint_end")
    if ms and me and now < me:
        rows.append({"tag": "维护", "text": "版本更新停服维护", "when": f"{md(ms)}–{me:%H:%M}"})

    def chars(items: list[dict[str, Any]], tag: str) -> None:
        names = [c for c in items if c["name"] not in skip]
        if not names:
            return
        start = min((c["start"] for c in names if c.get("start")), default=None)
        end = max((c["end"] for c in names if c.get("end")), default=None)
        when = ""
        if any(c.get("start") is None for c in names) and (me is None or now < me):
            when = "更新后开池"  # 公告写的是「更新維護結束後」，又不知道维护几点结束
        elif start and start > now:
            when = f"{md(start)} 开池"
        elif end:
            when = f"截止 {md(end)}"
        rows.append({"tag": tag, "text": "、".join(c["name"] for c in names), "when": when})

    chars(n.get("new") or [], "新角色")
    chars(n.get("rerun") or [], "复刻")
    story = n.get("story")
    if story:
        st = story.get("start")
        rows.append({
            "tag": "剧情",
            "text": story["name"],
            "when": f"{md(st)} 开始" if st and st > now else (f"截止 {md(story['end'])}" if story.get("end") else ""),
        })
    if n.get("skins"):
        rows.append({"tag": "时装", "text": "、".join(n["skins"][:3]), "when": ""})
    return rows
