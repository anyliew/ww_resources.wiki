#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ww_resources.wiki — 鸣潮角色面板图资源统计生成器

扫描 ww_resources/custom_role_pile 下的角色目录，统计每个角色的图片数量与占用大小，
角色名（中 / 英 / 韩 / 日）与性别通过 ww.nanoka.cc 查询，输出到 wiki 仓库根目录。

输出文件（全部自动生成，请勿手动编辑）：
  鸣潮角色面板图资源统计.md   总览：概览、分类占比、Top 10、待补齐提醒
  统计-全部角色.md            男女合计明细
  统计-女性角色.md            女性明细
  统计-男性角色.md            男性明细
  统计-漂泊者.md              名字含「漂泊者」的角色（主角各元素 / 性别形态）
  统计-待补齐角色.md          图片数少于阈值的角色（提醒补齐）
  统计-性别未知.md            仅当存在性别未公开的角色时生成
  角色名称与ID对照表.md       ww.nanoka.cc 的自动快照

注意：GitHub wiki 的页面名**不能包含 "/"**（会被重定向回首页），所以页面一律平铺在
仓库根目录，用「统计-」等前缀做逻辑分组，由 _Sidebar.md 提供导航。
images/、scripts/ 这类非页面目录不受此限制。

数据来源（公开静态资源，无需鉴权）：
  - https://ww.nanoka.cc/character                                 当前数据版本（页面内 static.nanoka.cc/ww/<ver>/ 探测）
  - https://static.nanoka.cc/ww/<ver>/character.json               角色 id → zh / en / ja / ko
  - https://static.nanoka.cc/ww/<ver>/zh/character/<id>.json       chara_info.sex

用法：
    python scripts/update_stats.py --pile ../ww_resources/custom_role_pile --wiki .
    python scripts/update_stats.py --pile ... --wiki . --version 3.8.5
    python scripts/update_stats.py --pile ... --wiki . --low-threshold 12
    python scripts/update_stats.py --pile ... --wiki . --repo anyliew/ww_resources

设计说明：
  - 仅使用标准库，GitHub Actions 无需 pip install；
  - 「最后更新」时间戳不参与变更判定，内容无变化时不写盘，避免无意义提交；
  - 性别未公开（官方返回 "Stay tuned"）时归入「性别未知」，可用 OVERRIDES 或 --override 补充；
  - 「漂泊者」是玩家主角，同一元素分男女两套立绘（如 1406 男 / 1408 女），
    既计入男女分类，也额外汇总成独立页面便于核对，两者刻意重复统计。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

SITE_URL = "https://ww.nanoka.cc/character"
STATIC_BASE = "https://static.nanoka.cc/ww"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

# 输出文件（相对 wiki 仓库根目录）
OUT_OVERVIEW = "鸣潮角色面板图资源统计.md"
OUT_ALL = "统计-全部角色.md"
OUT_FEMALE = "统计-女性角色.md"
OUT_MALE = "统计-男性角色.md"
OUT_ROVER = "统计-漂泊者.md"
OUT_LOW = "统计-待补齐角色.md"
OUT_UNKNOWN = "统计-性别未知.md"
OUT_CATALOG = "角色名称与ID对照表.md"

# 改版前的旧文件，生成时顺手清理
LEGACY_FILES = ["角色资源统计.md"]

# 本脚本管理的全部页面；某次未生成（例如「性别未知」已无人）时删掉残留文件，
# 否则会留下过期数据。
MANAGED_PAGES = [
    OUT_OVERVIEW, OUT_ALL, OUT_FEMALE, OUT_MALE, OUT_ROVER,
    OUT_LOW, OUT_UNKNOWN, OUT_CATALOG,
]

# 低于该图片数视为「待补齐」
DEFAULT_LOW_THRESHOLD = 10

# 名字里带这几个字的角色视为「漂泊者」（主角），额外单独汇总
ROVER_KEYWORD = "漂泊者"

# 官方档案尚未公开性别的角色（按 id 覆盖）。可随时用 --override 追加。
OVERRIDES = {
    "1512": "女",  # 莉莉：3.8.x 早期数据 chara_info.sex 为 "Stay tuned"，现已公开为「女」，保留兜底
}


def is_rover(row: dict) -> bool:
    return ROVER_KEYWORD in str(row.get("name") or "")

UA = "ww-resources-wiki-bot/1.1 (+https://github.com/anyliew/ww_resources)"
SGT = timezone(timedelta(hours=8))  # 新加坡时间 = UTC+8
DASH = "—"


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------
def http_get(url: str, timeout: int = 20, retries: int = 3) -> bytes:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            # 404 不重试（角色可能尚未收录）
            if e.code == 404:
                raise
            last = e
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"请求失败 {url}: {last}")


def get_json(url: str):
    return json.loads(http_get(url).decode("utf-8"))


def detect_version(explicit: str | None) -> str:
    if explicit:
        return explicit
    html = http_get(SITE_URL).decode("utf-8", "replace")
    m = re.search(r"static\.nanoka\.cc/ww/([0-9]+(?:\.[0-9]+)+)/", html)
    if not m:
        raise RuntimeError("无法从 ww.nanoka.cc 解析数据版本，请用 --version 指定")
    return m.group(1)


def load_catalog(version: str) -> dict:
    """id -> {zh, en, ja, ko, ...}"""
    data = get_json(f"{STATIC_BASE}/{version}/character.json")
    if not isinstance(data, dict):
        raise RuntimeError("character.json 结构异常")
    return data


def fetch_sex(version: str, cid: str) -> str | None:
    try:
        data = get_json(f"{STATIC_BASE}/{version}/zh/character/{cid}.json")
    except Exception:  # noqa: BLE001
        return None
    sex = str((data.get("chara_info") or {}).get("sex") or "").strip()
    if sex in ("男", "女"):
        return sex
    lowered = sex.lower()
    if lowered in ("male", "m"):
        return "男"
    if lowered in ("female", "f"):
        return "女"
    return None


# ---------------------------------------------------------------------------
# 本地扫描
# ---------------------------------------------------------------------------
def dir_image_stats(folder: Path) -> tuple[int, int]:
    """递归统计图片数量与字节数"""
    count = 0
    size = 0
    if not folder.is_dir():
        return count, size
    for p in folder.rglob("*"):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            try:
                count += 1
                size += p.stat().st_size
            except OSError:
                pass
    return count, size


def fmt_size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


def collect_rows(pile: Path, version: str, catalog: dict, overrides: dict) -> list[dict]:
    ids = sorted(
        (p.name for p in pile.iterdir() if p.is_dir() and p.name.isdigit()),
        key=lambda x: int(x),
    )
    if not ids:
        raise RuntimeError(f"未在 {pile} 找到角色目录")

    def build(cid: str) -> dict:
        meta = catalog.get(cid) or {}
        name = (meta.get("zh") or "").strip()
        count, size = dir_image_stats(pile / cid)
        sex = overrides.get(cid)
        if sex is None:
            sex = fetch_sex(version, cid)
        return {
            "id": cid,
            "name": name or DASH,
            "en": (meta.get("en") or "").strip() or DASH,
            "ko": (meta.get("ko") or "").strip() or DASH,
            "ja": (meta.get("ja") or "").strip() or DASH,
            "sex": sex or "未知",
            "count": count,
            "size": size,
            "listed": bool(meta),
        }

    # 并发查询性别（避免 60+ 次串行请求）
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(build, ids))
    return rows


# ---------------------------------------------------------------------------
# Markdown 片段
# ---------------------------------------------------------------------------
def cell(text: str) -> str:
    """表格单元格转义：竖线会被当成列分隔符"""
    return str(text).replace("|", "\\|")


def sex_cell(sex: str) -> str:
    """性别列统一呈现：女 / 男 / 未知"""
    return sex if sex in ("男", "女") else "未知"


def table(rows: list[dict], ctx: "Ctx", low_threshold: int | None = None) -> str:
    head = "| # | 角色 | 英文名 | 韩文名 | 日文名 | 角色 ID | 性别 | 图片数量 | 图片大小 | 图片链接 |"
    align = "| ---: | --- | --- | --- | --- | ---: | :-: | ---: | ---: | :-: |"
    if low_threshold is not None:
        head += " 还需补足 |"
        align += " ---: |"
    lines = [head, align]

    total_count = 0
    total_size = 0
    for i, r in enumerate(rows, 1):
        total_count += r["count"]
        total_size += r["size"]
        line = (
            f"| {i} | {cell(r['name'])} | {cell(r['en'])} | {cell(r['ko'])} | {cell(r['ja'])} "
            f"| {r['id']} | {sex_cell(r['sex'])} | {r['count']} | {fmt_size(r['size'])} "
            f"| [查看]({ctx.pile_url(r['id'])}) |"
        )
        if low_threshold is not None:
            line += f" {max(0, low_threshold - r['count'])} |"
        lines.append(line)

    footer = (
        f"| | **合计（{len(rows)} 位）** | | | | | | **{total_count}** | **{fmt_size(total_size)}** | |"
    )
    if low_threshold is not None:
        footer += " |"
    lines.append(footer)
    return "\n".join(lines)


class Ctx:
    """页面渲染上下文"""

    def __init__(self, version: str, pile_name: str, now: str, repo: str):
        self.version = version
        self.pile_name = pile_name
        self.now = now
        self.repo = repo
        self.branch = "main"
        self.base = f"https://github.com/{repo}/wiki"
        # 角色图片目录在 GitHub 上的路径，用于表格最后一列「图片链接」
        self.pile_base = f"https://github.com/{repo}/tree/{self.branch}/{pile_name}"

    def url(self, page: str) -> str:
        return f"{self.base}/{page}"

    def pile_url(self, cid: str) -> str:
        return f"{self.pile_base}/{cid}"

    def nav(self) -> str:
        return (
            f"🏠 [首页]({self.url('Home')}) ｜ "
            f"📊 [统计总览]({self.url('鸣潮角色面板图资源统计')}) ｜ "
            f"📖 [使用教程]({self.url('教程-快速开始')}) ｜ "
            f"🔖 [角色对照]({self.url('角色名称与ID对照表')})"
        )

    def header(self, title: str, subtitle: str | None = None) -> str:
        parts = [
            f"# {title}",
            "",
            "> 🤖 本页由 GitHub Actions 自动生成。",
            ">",
            f"> 最后更新：{self.now} (SGT) ｜ 数据版本：`{self.version}`（[ww.nanoka.cc]({SITE_URL})）"
            f" ｜ 统计目录：`{self.pile_name}`",
            "",
            self.nav(),
        ]
        if subtitle:
            parts += ["", subtitle]
        return "\n".join(parts) + "\n"

    def footer(self, extra: list[str] | None = None) -> str:
        bullets = [
            f"- 统计口径：`{self.pile_name}/<角色ID>/` 下所有图片文件"
            "（jpg / jpeg / png / webp / gif / bmp），**递归**统计子目录。",
            "- 角色中文名、英文名、韩文名、日文名与性别均来自 "
            f"[ww.nanoka.cc]({SITE_URL})；社区尚未收录的角色以 `{DASH}` 表示。",
            "- 排序：按角色 ID 升序（「待补齐」页按图片数量升序）。",
            "- 本页数据每次 `custom_role_pile/` 变更后由 GitHub Actions 自动重建。",
        ]
        if extra:
            bullets = extra + bullets
        return "\n---\n\n## 说明\n\n" + "\n".join(bullets) + "\n"


def section(title: str, items: list[dict], ctx: "Ctx", note: str = "",
            low_threshold: int | None = None) -> str:
    if not items:
        return f"## {title}\n\n暂无数据。\n"
    cnt = sum(r["count"] for r in items)
    size = sum(r["size"] for r in items)
    head = f"## {title}\n\n"
    if note:
        head += f"> {note}\n\n"
    head += f"共 **{len(items)}** 位角色，**{cnt}** 张图片，占用 **{fmt_size(size)}**。\n\n"
    return head + table(items, ctx, low_threshold) + "\n"


def _render(parts: list[str]) -> str:
    """拼接页面片段，压掉多余空行（片段自带结尾换行容易叠出 3 连换行）"""
    return re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).rstrip("\n") + "\n"


# ---------------------------------------------------------------------------
# 各页面
# ---------------------------------------------------------------------------
def build_overview(rows: list[dict], ctx: Ctx, low_threshold: int) -> str:
    female = [r for r in rows if r["sex"] == "女"]
    male = [r for r in rows if r["sex"] == "男"]
    unknown = [r for r in rows if r["sex"] == "未知"]
    rover = sorted([r for r in rows if is_rover(r)], key=lambda r: int(r["id"]))
    low = sorted([r for r in rows if r["count"] < low_threshold], key=lambda r: (r["count"], int(r["id"])))

    total_count = sum(r["count"] for r in rows)
    total_size = sum(r["size"] for r in rows)
    avg = total_count / len(rows) if rows else 0

    def pct(part: int) -> str:
        return f"{part / total_count * 100:.1f}%" if total_count else DASH

    def link(page: str, text: str) -> str:
        return f"[{text}]({ctx.url(page)})"

    groups = [
        ("全部角色（男女合计）", "统计-全部角色", rows),
        ("女性角色", "统计-女性角色", female),
        ("男性角色", "统计-男性角色", male),
    ]
    if unknown:
        groups.append(("性别未知", "统计-性别未知", unknown))

    out = [ctx.header(
        "鸣潮角色面板图资源统计",
        "本仓库 `custom_role_pile/` 收录的鸣潮角色面板图（立绘 / 头像等）数量与体积盘点，"
        "按男女分类列出，并标注需要补齐的角色。",
    )]

    out.append("## 概览\n")
    out.append("| 项目 | 数值 |")
    out.append("| --- | ---: |")
    out.append(f"| 角色总数 | {len(rows)} 位 |")
    out.append(f"| 女性角色 | {len(female)} 位 |")
    out.append(f"| 男性角色 | {len(male)} 位 |")
    out.append(f"| 性别未知 | {len(unknown)} 位 |")
    out.append(f"| 图片总数 | {total_count} 张 |")
    out.append(f"| 图片总大小 | {fmt_size(total_size)} |")
    out.append(f"| 平均每角色 | {avg:.1f} 张 |")
    out.append(f"| 待补齐角色（< {low_threshold} 张） | {len(low)} 位 |")
    out.append(
        f"| 其中「{ROVER_KEYWORD}」各形态 | {len(rover)} 位 / "
        f"{sum(r['count'] for r in rover)} 张 |"
    )
    out.append("")

    out.append("## 分类统计\n")
    out.append("| 分类 | 角色数 | 图片数量 | 图片大小 | 图片占比 | 明细 |")
    out.append("| --- | ---: | ---: | ---: | ---: | --- |")
    for title, page, items in groups:
        cnt = sum(r["count"] for r in items)
        size = sum(r["size"] for r in items)
        out.append(
            f"| {title} | {len(items)} | {cnt} | {fmt_size(size)} | {pct(cnt)} | {link(page, '查看')} |"
        )
    out.append(
        f"| {ROVER_KEYWORD}（各形态，与男女分类重叠） | {len(rover)} "
        f"| {sum(r['count'] for r in rover)} | {fmt_size(sum(r['size'] for r in rover))} "
        f"| {pct(sum(r['count'] for r in rover))} | {link('统计-漂泊者', '查看')} |"
    )
    out.append(
        f"| 待补齐（< {low_threshold} 张） | {len(low)} | {sum(r['count'] for r in low)} "
        f"| {fmt_size(sum(r['size'] for r in low))} | {pct(sum(r['count'] for r in low))} "
        f"| {link('统计-待补齐角色', '查看')} |"
    )
    out.append("")

    top = sorted(rows, key=lambda r: (-r["count"], int(r["id"])))[:10]
    out.append("## 图片数量 Top 10\n")
    out.append("| 排名 | 角色 | 角色 ID | 性别 | 图片数量 | 图片大小 | 图片链接 |")
    out.append("| ---: | --- | ---: | :-: | ---: | ---: | :-: |")
    for i, r in enumerate(top, 1):
        out.append(
            f"| {i} | {cell(r['name'])} | {r['id']} | {sex_cell(r['sex'])} "
            f"| {r['count']} | {fmt_size(r['size'])} | [查看]({ctx.pile_url(r['id'])}) |"
        )
    out.append("")

    out.append(f"## 「{ROVER_KEYWORD}」概况\n")
    if rover:
        names = "、".join(f"{r['name']}（{sex_cell(r['sex'])}，{r['count']} 张）" for r in rover)
        out.append(
            f"主角「{ROVER_KEYWORD}」按元素与性别拆成多个角色 ID，共收录 **{len(rover)}** 个形态：{names}。\n"
        )
        out.append(
            f"完整明细见 {link('统计-漂泊者', f'统计-{ROVER_KEYWORD}')}。"
            "该页与男女分类**刻意重叠**，用于单独核对主角立绘是否补齐。\n"
        )
    else:
        out.append(f"当前没有名字含「{ROVER_KEYWORD}」的角色目录。\n")

    out.append(f"## 待补齐提醒（< {low_threshold} 张）\n")
    if low:
        names = "、".join(f"{r['name']}（{r['count']} 张）" for r in low[:8])
        more = f" 等 **{len(low)}** 位" if len(low) > 8 else ""
        out.append(f"以下角色图片数量偏少，欢迎补充：{names}{more}。\n")
        out.append(f"完整清单见 {link('统计-待补齐角色', '待补齐角色')}。\n")
    else:
        out.append(f"当前所有角色图片数均 ≥ {low_threshold} 张，暂无需要补齐的角色。\n")

    out.append(ctx.footer())
    return _render(out)


def build_group_page(title: str, items: list[dict], ctx: Ctx, intro: str) -> str:
    out = [ctx.header(title, intro)]
    out.append(section(title, items, ctx))
    out.append(ctx.footer())
    return _render(out)


def build_low_page(low: list[dict], ctx: Ctx, low_threshold: int) -> str:
    out = [ctx.header(
        "待补齐角色",
        f"图片数量少于 **{low_threshold}** 张的角色清单，按数量升序排列，用于提醒仓库维护者优先补齐。"
        "「还需补足」列 = 达到该阈值还差的张数。",
    )]
    if not low:
        out.append(f"## 暂无待补齐角色\n\n当前所有角色图片数均已 ≥ {low_threshold} 张。\n")
    else:
        cnt = sum(r["count"] for r in low)
        size = sum(r["size"] for r in low)
        need = sum(max(0, low_threshold - r["count"]) for r in low)
        out.append("## 待补齐清单\n")
        out.append(
            f"共 **{len(low)}** 位角色，现有 **{cnt}** 张图片（{fmt_size(size)}），"
            f"全部补齐到 {low_threshold} 张还需 **{need}** 张。\n"
        )
        out.append(table(low, ctx, low_threshold))
        out.append("")
        out.append("## 按缺口排序\n")
        out.append("| 角色 | 角色 ID | 性别 | 现有 | 缺 |")
        out.append("| --- | ---: | :-: | ---: | ---: |")
        for r in sorted(low, key=lambda x: (-(low_threshold - x["count"]), int(x["id"]))):
            out.append(
                f"| {cell(r['name'])} | {r['id']} | {sex_cell(r['sex'])} "
                f"| {r['count']} | {low_threshold - r['count']} |"
            )
        out.append("")
    out.append(ctx.footer([
        f"- 补齐方式：把图片放进 `{ctx.pile_name}/<角色ID>/` 下对应子目录，"
        "推送后本页会自动更新。",
    ]))
    return _render(out)


def build_rover_page(rover: list[dict], ctx: Ctx, low_threshold: int) -> str:
    out = [ctx.header(
        f"{ROVER_KEYWORD}（各形态）",
        f"名字含「{ROVER_KEYWORD}」的角色单独汇总。主角每个元素有男 / 女两套立绘，"
        "因此同一元素会出现两个 ID，这里一并列出方便核对是否成对补齐。",
    )]
    rover = sorted(rover, key=lambda r: int(r["id"]))
    out.append(section(f"{ROVER_KEYWORD}各形态", rover, ctx, low_threshold=low_threshold))

    if rover:
        # 按元素（名字里「·」之后的部分）分组，检查男女是否成对
        out.append("## 按元素核对\n")
        out.append("| 元素 | 形态数 | 男性 | 女性 | 未知 | 图片合计 | 状态 |")
        out.append("| --- | ---: | ---: | ---: | ---: | ---: | --- |")
        buckets: dict[str, list[dict]] = {}
        for r in rover:
            elem = r["name"].split("·", 1)[1] if "·" in r["name"] else r["name"]
            buckets.setdefault(elem, []).append(r)
        for elem, items in sorted(buckets.items()):
            n_m = sum(1 for r in items if r["sex"] == "男")
            n_f = sum(1 for r in items if r["sex"] == "女")
            n_u = sum(1 for r in items if r["sex"] not in ("男", "女"))
            cnt = sum(r["count"] for r in items)
            if n_m and n_f and not n_u:
                state = "✅ 男女齐全"
            elif n_m or n_f:
                state = "⚠️ 缺一性别形态"
            else:
                state = "❓ 性别未公开"
            out.append(
                f"| {cell(elem)} | {len(items)} | {n_m} | {n_f} | {n_u} | {cnt} | {state} |"
            )
        out.append("")

        lack = [r for r in rover if r["count"] < low_threshold]
        if lack:
            out.append(f"## 待补齐（< {low_threshold} 张）\n")
            names = "、".join(f"{r['name']}（{sex_cell(r['sex'])}，{r['count']} 张）" for r in lack)
            out.append(f"{names} 的图片数量偏少，建议优先补齐。\n")

    out.append(ctx.footer([
        f"- 「{ROVER_KEYWORD}」既计入男女分类，也在本页单独汇总，两处数据刻意重复。",
    ]))
    return _render(out)


def build_unknown_page(unknown: list[dict], ctx: Ctx) -> str:
    out = [ctx.header(
        "性别未知",
        "官方档案尚未公开这些角色的性别（ww.nanoka.cc 返回 `Stay tuned`），"
        "可在脚本 `OVERRIDES` 中补充，或用 `--override <ID>=男/女` 临时指定。",
    )]
    out.append(section("性别未知", unknown, ctx))
    out.append(ctx.footer())
    return _render(out)


def build_catalog_page(catalog: dict, rows: list[dict], ctx: Ctx, sex_map: dict | None = None) -> str:
    """角色名称与 ID 对照表：以 ww.nanoka.cc 的 character.json 为准（含本仓库尚未收录的角色）"""
    have = {r["id"]: r["count"] for r in rows}
    sexes = dict(sex_map or {})
    sexes.update({r["id"]: r["sex"] for r in rows})
    ids = sorted(catalog.keys(), key=lambda x: (0, int(x)) if str(x).isdigit() else (1, 0))

    out = [ctx.header(
        "角色名称与 ID 对照表",
        "角色 ID 与中 / 英 / 韩 / 日文名称以官方社区数据站 "
        f"[ww.nanoka.cc]({SITE_URL}) 为准，本页只是它的自动快照；"
        "如需最新或更完整的信息（立绘、属性、武器等）请直接查阅该站点。",
    )]
    out.append("## 数据来源\n")
    out.append(f"- 索引文件：`{STATIC_BASE}/<数据版本>/character.json`")
    out.append(f"- 站点页面：[{SITE_URL}]({SITE_URL})")
    out.append(f"- 当前快照版本：`{ctx.version}`，共 **{len(ids)}** 条")
    out.append("")
    out.append("> 本仓库的目录名即角色 ID，例如 `custom_role_pile/1102/` 对应「散华」。"
               "「本仓库图片数」列中 `—` 表示尚未收录该角色的图片目录。\n")
    out.append("## 对照表\n")
    out.append("| 角色 ID | 性别 | 中文名 | 英文名 | 韩文名 | 日文名 | 本仓库图片数 |")
    out.append("| ---: | :-: | --- | --- | --- | --- | ---: |")
    for cid in ids:
        meta = catalog.get(cid) or {}
        zh = (meta.get("zh") or "").strip() or DASH
        en = (meta.get("en") or "").strip() or DASH
        ko = (meta.get("ko") or "").strip() or DASH
        ja = (meta.get("ja") or "").strip() or DASH
        cnt = have.get(str(cid))
        cell_cnt = DASH if cnt is None else str(cnt)
        sex = sexes.get(str(cid))
        sex_txt = sex_cell(sex) if sex else DASH
        out.append(
            f"| {cid} | {sex_txt} | {cell(zh)} | {cell(en)} | {cell(ko)} | {cell(ja)} | {cell_cnt} |"
        )
    out.append("")
    out.append(ctx.footer())
    return _render(out)


def build_all(rows: list[dict], ctx: Ctx, low_threshold: int, catalog: dict,
              sex_map: dict | None = None) -> dict[str, str]:
    female = [r for r in rows if r["sex"] == "女"]
    male = [r for r in rows if r["sex"] == "男"]
    unknown = [r for r in rows if r["sex"] == "未知"]
    rover = [r for r in rows if is_rover(r)]
    low = sorted([r for r in rows if r["count"] < low_threshold], key=lambda r: (r["count"], int(r["id"])))

    pages: dict[str, str] = {
        OUT_OVERVIEW: build_overview(rows, ctx, low_threshold),
        OUT_ALL: build_group_page(
            "全部角色",
            rows,
            ctx,
            f"`{ctx.pile_name}/` 下全部 {len(rows)} 位角色的图片数量与体积，男女合计。",
        ),
        OUT_FEMALE: build_group_page("女性角色", female, ctx, "按性别筛出的女性角色明细。"),
        OUT_MALE: build_group_page("男性角色", male, ctx, "按性别筛出的男性角色明细。"),
        OUT_ROVER: build_rover_page(rover, ctx, low_threshold),
        OUT_LOW: build_low_page(low, ctx, low_threshold),
        OUT_CATALOG: build_catalog_page(catalog, rows, ctx, sex_map),
    }
    if unknown:
        pages[OUT_UNKNOWN] = build_unknown_page(unknown, ctx)
    return pages


# ---------------------------------------------------------------------------
def strip_time(text: str) -> str:
    """「最后更新」时间戳不参与变更判定，避免每次运行都产生无意义提交"""
    return re.sub(r"最后更新：[^｜\n]*", "最后更新：", text)


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 wiki 角色面板图资源统计页")
    ap.add_argument("--pile", type=Path, required=True, help="custom_role_pile 目录")
    ap.add_argument("--wiki", type=Path, required=True, help="wiki 仓库根目录")
    ap.add_argument("--version", default=None, help="数据版本，默认自动探测")
    ap.add_argument("--override", action="append", default=[], metavar="ID=男/女", help="人工指定性别")
    ap.add_argument("--repo", default="anyliew/ww_resources", help="owner/repo，用于生成 wiki 链接")
    ap.add_argument("--low-threshold", type=int, default=DEFAULT_LOW_THRESHOLD,
                    help=f"待补齐阈值（默认 {DEFAULT_LOW_THRESHOLD} 张）")
    args = ap.parse_args()

    if not args.pile.is_dir():
        print(f"[错误] 目录不存在: {args.pile}", file=sys.stderr)
        return 1

    overrides = dict(OVERRIDES)
    for item in args.override:
        if "=" not in item:
            print(f"[警告] 忽略无效 --override: {item}", file=sys.stderr)
            continue
        cid, sex = item.split("=", 1)
        sex = sex.strip()
        if sex in ("男", "女"):
            overrides[cid.strip()] = sex

    version = detect_version(args.version)
    print(f"[信息] 数据版本: {version}")
    catalog = load_catalog(version)
    print(f"[信息] 角色索引: {len(catalog)} 条")

    rows = collect_rows(args.pile, version, catalog, overrides)
    missing = [r["id"] for r in rows if not r["listed"]]
    if missing:
        print(f"[警告] {len(missing)} 个目录未在 ww.nanoka.cc 收录: {', '.join(missing)}")

    # 对照表覆盖 ww.nanoka.cc 全量角色，缺目录的角色也要知道性别
    known = {r["id"] for r in rows}
    extra = [str(c) for c in catalog if str(c).isdigit() and str(c) not in known]
    sex_map: dict[str, str] = {}
    if extra:
        def _sex_of(cid: str) -> str:
            return overrides.get(cid) or fetch_sex(version, cid) or "未知"

        with ThreadPoolExecutor(max_workers=8) as pool:
            sex_map = dict(zip(extra, pool.map(_sex_of, extra)))
        print(f"[信息] 对照表补充性别: {len(sex_map)} 条")

    now = datetime.now(SGT).strftime("%Y-%m-%d %H:%M")
    ctx = Ctx(version, args.pile.name, now, args.repo)
    pages = build_all(rows, ctx, args.low_threshold, catalog, sex_map)

    changed = []
    for rel, content in pages.items():
        out = args.wiki / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        old = out.read_text(encoding="utf-8") if out.exists() else None
        if old is not None and strip_time(old) == strip_time(content):
            print(f"[跳过] 无变化: {rel}")
            continue
        out.write_text(content, encoding="utf-8", newline="\n")
        changed.append(rel)
        print(f"[写入] {rel}")

    # 本次未生成的受管页面（如「性别未知」已无人）删掉，避免留下过期数据
    for rel in MANAGED_PAGES:
        if rel in pages:
            continue
        p = args.wiki / rel
        if p.exists():
            p.unlink()
            changed.append(f"(删除) {rel}")
            print(f"[删除] 本次未生成 {rel}")

    # 清理改版前的旧文件
    for legacy in LEGACY_FILES:
        p = args.wiki / legacy
        if p.exists():
            p.unlink()
            changed.append(f"(删除) {legacy}")
            print(f"[删除] 旧文件 {legacy}")

    total_count = sum(r["count"] for r in rows)
    total_size = sum(r["size"] for r in rows)
    print(f"[统计] 角色 {len(rows)} 位 ｜ 图片 {total_count} 张 ｜ 占用 {fmt_size(total_size)}")
    print(
        "[分类] 女 %d 位 ｜ 男 %d 位 ｜ 未知 %d 位 ｜ 待补齐 %d 位 ｜ %s %d 位"
        % (
            sum(1 for r in rows if r["sex"] == "女"),
            sum(1 for r in rows if r["sex"] == "男"),
            sum(1 for r in rows if r["sex"] == "未知"),
            sum(1 for r in rows if r["count"] < args.low_threshold),
            ROVER_KEYWORD,
            sum(1 for r in rows if is_rover(r)),
        )
    )
    print(f"[结果] {'更新 %d 个文件' % len(changed) if changed else '全部页面均无变化'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
