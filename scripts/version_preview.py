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
            pk = re.search(r"(限時招募|特殊招募|常駐招募)", ln)
            if pk:
                current["pool"] = pk.group(1)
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
        # 日历保留繁体：插件按「復刻」「限時」「的時裝」这些繁体字判断类型，展示时再转简体
        "calendar": build_calendar(body, span, new_chars, reruns),
    }


def _blocks(body: list[str]) -> list[tuple[str, str, list[str]]]:
    """公告正文切成（大标题, 小标题, 该小节的行）。没有小节的大标题自己算一块。"""
    out: list[tuple[str, str, list[str]]] = []
    major = ""
    cur: tuple[str, str, list[str]] | None = None
    for ln in body:
        mm = re.match(r"^(\d{1,2})\.\s*(\S.*)$", ln)
        if mm and not re.match(r"^\d+\.\d", ln):
            major = mm.group(2).strip()
            cur = (major, major, [])
            out.append(cur)
            continue
        sm = re.match(r"^\d{1,2}\.\d{1,2}\s*(\S.*)$", ln)
        if sm:
            cur = (major, sm.group(1).strip(), [])
            out.append(cur)
            continue
        if cur is not None:
            cur[2].append(ln)
    return out


def merge_calendar(
    base: dict[str, list[dict[str, Any]]],
    extra: dict[str, list[dict[str, Any]]] | None,
    now: datetime,
    norm: Callable[[str], str] = lambda x: x,
) -> tuple[dict[str, list[dict[str, Any]]], int]:
    """把公告整理出的日历条目补进 Blablalink 的日历，返回（合并后的日历, 补进来的条数）。

    官方日历已经有的不补：同分组、开始和结束都在 3 小时以内算同一条
    （公告按秒写 4:59:59，日历常是 3:59:59 或 22:59:59，差几个小时内都当作一样）；
    卡池还要求角色名一致。已经结束超过一天的不补。
    """
    out = {g: list(v) for g, v in (base or {}).items()}
    added = 0
    tol = 3 * 3600
    cutoff = now.timestamp() - 86400

    def num(v: Any) -> float:
        try:
            n = float(v or 0)
        except (TypeError, ValueError):
            return 0.0
        return n / 1000 if n > 1e12 else n  # 统一成秒：官方日历 / 公告任一边写成毫秒都按同一条算

    def names(it: dict[str, Any]) -> set[str]:
        return {norm(str((c or {}).get("name") or "")) for c in it.get("characters") or []}

    def same_kind(a: dict[str, Any], b: dict[str, Any]) -> bool:
        ta, tb = str(a.get("type") or "").lower(), str(b.get("type") or "").lower()
        if group == "character_gacha":
            return bool(names(a) & names(b))
        if group == "raid":  # 日历里协同作战 / 单人突击的类型名不一定和这里一样，按关键词比
            keys = ("coop", "solo", "union", "guild", "rush")
            return any(k in ta and k in tb for k in keys) or ta == tb
        return ta == tb

    for group, items in (extra or {}).items():
        base_items = list(out.get(group) or [])  # 只和官方日历原有的比，公告条目之间不互相判重
        have = out.setdefault(group, [])
        for it in items or []:
            st, en = num(it.get("start_time")), num(it.get("end_time"))
            if en <= cutoff:
                continue
            dup = any(
                abs(num(h.get("end_time")) - en) <= tol
                and not (st and num(h.get("start_time")) and abs(num(h.get("start_time")) - st) > tol)
                and same_kind(it, h)
                for h in base_items
            )
            if not dup:
                have.append({**it, "from_notice": True})
                added += 1
    return out, added


def _ts(dt: datetime | None) -> int:
    return int(dt.timestamp()) if dt else 0


def build_calendar(
    body: list[str],
    span: Callable[[str], tuple[datetime | None, datetime | None]],
    new_chars: list[dict[str, Any]],
    reruns: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """把版本公告整理成和 Blablalink 活动日历（GetCalendarDetail）一样的分组和字段。

    字段：type / name / start_time / end_time（Unix 秒），卡池带 characters，
    时装类带 description（「角色的時裝」）和 costume_name，插件按原来的逻辑直接读。
    只收有结束时间的条目；竞技场、模拟室、商店重新上架、礼包不收（日历里也没有或插件不用）。
    """
    cal: dict[str, list[dict[str, Any]]] = {
        "character_gacha": [], "skin_gacha": [], "version_event": [], "raid": [],
    }
    flat = re.sub(r"\s+", " ", "\n".join(body))

    def item(kind: str, name: str, start: datetime | None, end: datetime | None, **extra: Any) -> dict[str, Any]:
        return {"type": kind, "name": name, "start_time": _ts(start), "end_time": _ts(end), **extra}

    # 卡池：每个角色一条
    for chars, rerun in ((new_chars, False), (reruns, True)):
        for c in chars:
            if not c.get("end"):
                continue
            kind = c.get("pool") or "限時招募"
            cal["character_gacha"].append(item(
                "PickupGachaEvent", kind + ("復刻" if rerun else ""), c.get("start"), c.get("end"),
                characters=[{"name": c["name"]}],
            ))

    def costume_of(name: str, text: str) -> tuple[str, str]:
        """找某个活动 / PASS 送的时装：返回（角色, 时装名）。"""
        n = re.escape(name).replace(r"\ ", r"\s*")
        m = re.search(r"【([^】]{1,20})】的限定時裝【([^】]{1,24})】", text)
        if m:
            return m.group(1), m.group(2)
        m = re.search(r"【([^】]{2,40}?)\s*-\s*([^】]{1,24})】可在[^。]{0,40}?" + n, flat, re.I)
        if m:
            return m.group(1), m.group(2)
        m = re.search(n + r"[^。]{0,200}?獲得【([^】]{2,40}?)\s*-\s*([^】]{1,24})】", flat, re.I)
        if m:
            return m.group(1), m.group(2)
        return "", ""

    for major, title, lines in _blocks(body):
        text = " ".join(lines)
        first = next((ln for ln in lines if _SPAN_RE.search(ln)), "")
        start, end = span(first) if first else (None, None)
        # 协同作战：每个 Boss 一行「【水晶洞穴】：2026年12月4日12:00:00～…」
        if "協同作戰" in title:
            boss = 0
            for ln in lines:
                bm = re.match(r"^【([^】]{1,20})】\s*[:：]", ln)
                if bm and _SPAN_RE.search(ln):
                    st, en = span(ln)
                    cal["raid"].append(item("Cooperation", bm.group(1), st, en))
                    boss += 1
            # 现在的公告是整块写一个「活動期間：…」，不再按 BOSS 分行，这时用整块时段
            if not boss and start and end:
                cal["raid"].append(item("Cooperation", title, start, end))
            continue
        if end is None:
            continue
        if "突擊狂潮" in title or "Raid Rush" in title:
            # 突击狂潮（Raid Rush）：结算全年单人突击的限时玩法，期间没有个人突袭和联盟突袭
            cal["raid"].append(item("RaidRushEvent", "突擊狂潮", start, end))
        elif "單人突擊" in title:
            cal["raid"].append(item("SoloRaid", title, start, end))
        elif "聯盟突襲" in title:
            cal["raid"].append(item("UnionRaid", title, start, end))
        elif title.startswith("時裝抽取"):
            label = re.sub(r"^時裝抽取\s*[:：]\s*", "", title)
            who, _, skin = label.rpartition(" - ")
            cal["skin_gacha"].append(item(
                "BoxGachaEvent", "時裝抽取", start, end,
                description=f"{who}的時裝" if who else "", costume_name=skin or label,
            ))
        elif re.search(r"PASS", title, re.I) and ("商品" in major or "PASS" in major.upper()):
            kind = "SeasonPass" if re.search(r"mission\s*pass", title, re.I) else "EventPass"
            who, skin = costume_of(title, text)
            cal["skin_gacha"].append(item(
                kind, title, start, end,
                description=f"{who}的時裝" if who else "", costume_name=skin,
            ))
        elif re.search(r"劇情活動", title):
            name = re.sub(r"^.*?劇情活動\s*[:：]\s*", "", title)
            cal["version_event"].append(item("FieldHubEvent", name, start, end))
        elif re.search(r"簽到|login", title, re.I):
            name = re.sub(r"^.*?(?:簽到活動|Login活動)\s*[-–—:：]?\s*", "", title).strip() or title
            who, skin = costume_of(name, text)
            if skin:
                cal["skin_gacha"].append(item(
                    "LoginEvent", name, start, end, description=f"{who}的時裝", costume_name=skin,
                ))
            else:
                cal["version_event"].append(item("LoginEvent", name, start, end))
        elif title.startswith("小遊戲"):
            # FULL BURST DAY、Daily Bonus 这类小加成官方日历也不收，这里只补小游戏
            name = re.sub(r"^小遊戲\s*[:：]\s*", "", title).strip()
            cal["version_event"].append(item("MiniGame", f"小遊戲 {name}", start, end))
    return cal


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
        self.state: dict[str, Any] = {"last_id": SEED_ID, "notice": None, "checked": 0, "rush": []}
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
            cal = n.get("calendar")  # 日历部分保持繁体，见 parse_notice
            n = _t2s_deep({k: v for k, v in n.items() if k != "calendar"}, self.t2s)
            n["calendar"] = cal or {}
            self.state["notice"] = n
            self._remember_rush(n)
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
                self._remember_rush(notice)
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

    def _remember_rush(self, notice: dict[str, Any] | None) -> None:
        """把公告里的「突擊狂潮」时段记进状态。

        公告维护结束后只留 24 小时，可突击狂潮要开一个月；单独记下来，
        公告过期后玩法条还能一直挂到它结束。
        """
        cal = (notice or {}).get("calendar") or {}
        found: list[list[int]] = []
        for it in cal.get("raid") or []:
            if not isinstance(it, dict) or "rush" not in str(it.get("type") or "").lower():
                continue
            try:
                st, en = int(it.get("start_time") or 0), int(it.get("end_time") or 0)
            except (TypeError, ValueError):
                continue
            if en > 0:
                found.append([st, en])
        if not found:
            return
        cutoff = time.time() - 86400
        cur: list[list[int]] = []
        for x in self.state.get("rush") or []:
            try:
                if int(x[1]) > cutoff:
                    cur.append([int(x[0]), int(x[1])])
            except (TypeError, ValueError, IndexError):
                continue
        for st, en in found:
            if not any(abs(en - o[1]) <= 3600 for o in cur):
                cur.append([st, en])
        self.state["rush"] = cur

    def rush(self, now: datetime | None = None) -> list[tuple[datetime, datetime]]:
        """记下的突击狂潮时段（公告过期后仍保留）；结束超过一天的不再给。"""
        now = now or datetime.now(CN_TZ)
        cutoff = now.timestamp() - 86400
        out: list[tuple[datetime, datetime]] = []
        for x in self.state.get("rush") or []:
            try:
                st, en = int(x[0]), int(x[1])
            except (TypeError, ValueError, IndexError):
                continue
            if en > cutoff:
                out.append((datetime.fromtimestamp(st, CN_TZ), datetime.fromtimestamp(en, CN_TZ)))
        return out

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


def preview_rows(
    n: dict[str, Any],
    now: datetime,
    skip_names: set[str] | None = None,
    only_maint: bool = False,
) -> list[dict[str, str]]:
    """拼成卡片的行：[{tag, text, when}]，时间已经是上海时间。

    only_maint：公告已经并进活动日历时，卡池 / 剧情 / 时装会出现在「即将开始」「UP 角色」里，
    这里只留停服维护一行，避免重复。
    """
    skip = skip_names or set()
    rows: list[dict[str, str]] = []
    ms, me = n.get("maint_start"), n.get("maint_end")
    if ms and me and now < me:
        rows.append({"tag": "维护", "text": "版本更新停服维护", "when": f"{md(ms)}–{me:%H:%M}"})
    if only_maint:
        return rows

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
