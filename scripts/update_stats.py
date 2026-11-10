#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ww_resources.wiki 角色资源统计生成器

扫描 ww_resources/custom_role_pile 下的角色目录，统计每个角色的图片数量与大小，
角色名 / 性别通过 ww.nanoka.cc 查询，输出 Markdown 统计页到 wiki 仓库。

数据来源（均为公开静态资源，无需鉴权）：
  - https://ww.nanoka.cc/character                       当前数据版本（从 og:image 的 ?v= 提取）
  - https://static.nanoka.cc/ww/<version>/character.json 角色 id → 多语言名称
  - https://static.nanoka.cc/ww/<version>/zh/character/<id>.json  chara_info.sex

用法：
    python scripts/update_stats.py \
        --pile ../ww_resources/custom_role_pile \
        --wiki .

    # 指定版本（跳过自动探测）
    python scripts/update_stats.py --pile ... --wiki . --version 3.8.5

设计说明：
  - 仅使用标准库，GitHub Actions 无需 pip install
  - 性别缺失（官方未公开，值为 "Stay tuned"）时归入「性别未知」，
    可通过 OVERRIDES 或 --override 1512=女 人工补充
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
OUTPUT_NAME = "角色资源统计.md"

# 官方档案尚未公开性别的角色（按 id 覆盖）。可随时在命令行用 --override 追加。
OVERRIDES = {
    "1512": "女",  # 莉莉：3.8.5 数据中 chara_info.sex 仍为 "Stay tuned"
}

UA = "ww-resources-wiki-bot/1.0 (+https://github.com/anyliew/ww_resources)"
CST = timezone(timedelta(hours=8))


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
    # 兼容英文/异常值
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
        name = meta.get("zh") or meta.get("en") or f"未知角色({cid})"
        count, size = dir_image_stats(pile / cid)
        sex = overrides.get(cid)
        if sex is None:
            sex = fetch_sex(version, cid)
        return {
            "id": cid,
            "name": name,
            "sex": sex or "未知",
            "count": count,
            "size": size,
        }

    # 并发查询性别（避免 60+ 次串行请求）
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(build, ids))
    return rows


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def table(rows: list[dict]) -> str:
    lines = [
        "| # | 角色 | 角色 ID | 图片数量 | 图片大小 |",
        "| ---: | --- | ---: | ---: | ---: |",
    ]
    total_count = 0
    total_size = 0
    for i, r in enumerate(rows, 1):
        total_count += r["count"]
        total_size += r["size"]
        lines.append(f"| {i} | {r['name']} | {r['id']} | {r['count']} | {fmt_size(r['size'])} |")
    lines.append(f"| | **合计（{len(rows)} 位）** | | **{total_count}** | **{fmt_size(total_size)}** |")
    return "\n".join(lines)


def build_markdown(rows: list[dict], version: str, pile: Path, now_str: str | None = None) -> str:
    female = [r for r in rows if r["sex"] == "女"]
    male = [r for r in rows if r["sex"] == "男"]
    unknown = [r for r in rows if r["sex"] == "未知"]
    total_count = sum(r["count"] for r in rows)
    total_size = sum(r["size"] for r in rows)
    now = now_str or datetime.now(CST).strftime("%Y-%m-%d %H:%M (UTC+8)")

    def section(title: str, items: list[dict], note: str = "") -> str:
        if not items:
            return f"## {title}\n\n暂无数据。\n"
        body = table(items)
        cnt = sum(r["count"] for r in items)
        size = sum(r["size"] for r in items)
        head = f"## {title}\n\n"
        if note:
            head += f"> {note}\n\n"
        head += f"共 **{len(items)}** 位角色，**{cnt}** 张图片，占用 **{fmt_size(size)}**。\n\n"
        return head + body + "\n"

    parts = [
        "# 角色面板资源统计\n",
        "> 本页由 GitHub Actions 自动生成，请勿手动编辑。",
        f">\n> 最后更新：{now} ｜ 数据版本：`{version}`（ww.nanoka.cc） ｜ 统计目录：`{pile.name}`\n",
        "## 总览\n",
        "| 项目 | 数值 |",
        "| --- | ---: |",
        f"| 角色总数 | {len(rows)} 位 |",
        f"| 女性角色 | {len(female)} 位 |",
        f"| 男性角色 | {len(male)} 位 |",
        f"| 性别未知 | {len(unknown)} 位 |",
        f"| 图片总数 | {total_count} 张 |",
        f"| 图片总大小 | {fmt_size(total_size)} |",
        "",
        section("全部角色（男女合计）", rows),
        section("女性角色", female),
        section("男性角色", male),
    ]
    if unknown:
        parts.append(
            section(
                "性别未知",
                unknown,
                "官方档案尚未公开性别（ww.nanoka.cc 返回 `Stay tuned`），可在脚本 `OVERRIDES` 中补充。",
            )
        )
    parts.append(
        "\n---\n\n"
        "## 说明\n\n"
        "- 统计口径：`custom_role_pile/<角色ID>/` 下所有图片文件（jpg/jpeg/png/webp/gif/bmp），递归统计。\n"
        "- 角色名与性别来自 [ww.nanoka.cc](https://ww.nanoka.cc/character)。\n"
        "- 排序：按角色 ID 升序。\n"
    )
    return "\n".join(parts)


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="生成 wiki 角色资源统计页")
    ap.add_argument("--pile", type=Path, required=True, help="custom_role_pile 目录")
    ap.add_argument("--wiki", type=Path, required=True, help="wiki 仓库根目录")
    ap.add_argument("--version", default=None, help="数据版本，默认自动探测")
    ap.add_argument("--out", default=OUTPUT_NAME, help=f"输出文件名（默认 {OUTPUT_NAME}）")
    ap.add_argument("--override", action="append", default=[], metavar="ID=男/女", help="人工指定性别")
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

    md = build_markdown(rows, version, args.pile)
    out = args.wiki / args.out
    out.parent.mkdir(parents=True, exist_ok=True)

    def strip_time(text: str) -> str:
        # 「最后更新」时间戳不参与变更判定，避免每次运行都产生无意义提交
        return re.sub(r"最后更新：[^｜\n]*", "最后更新：", text)

    old = out.read_text(encoding="utf-8") if out.exists() else None
    if old is not None and strip_time(old) == strip_time(md):
        print(f"[信息] 内容无变化: {out}")
        return 0
    out.write_text(md, encoding="utf-8", newline="\n")

    total_count = sum(r["count"] for r in rows)
    total_size = sum(r["size"] for r in rows)
    print(f"[完成] 已写入 {out}")
    print(f"[统计] 角色 {len(rows)} 位 ｜ 图片 {total_count} 张 ｜ 占用 {fmt_size(total_size)}")
    print(
        "[分类] 女 %d 位 ｜ 男 %d 位 ｜ 未知 %d 位"
        % (
            sum(1 for r in rows if r["sex"] == "女"),
            sum(1 for r in rows if r["sex"] == "男"),
            sum(1 for r in rows if r["sex"] == "未知"),
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
