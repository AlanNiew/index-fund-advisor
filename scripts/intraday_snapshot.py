#!/usr/bin/env python3
"""盘中涨跌快照 —— 工作日 14:30 取一次「今日涨跌」，发一封短邮件。

口径必须说清楚（2026-12 实测的现状，见 README「盘中涨跌快照」）：

- **场内 ETF / LOF**（如 161725 白酒基金）→ 新浪实时行情，真实成交价涨跌幅；
- **场外指数联接**（如 110020 / 012761 / 012734）→ 取**其跟踪指数或对应场内 ETF**
  的实时涨跌幅，标注「指数参考」。场外基金没有官方盘中净值：天天基金 `fundgz`
  接口已 404、东财 `FundMNFInfo` 的 `GSZ/GSZZL` 全为 null、估算列表返回「暂无数据」，
  所以这里不假装能给出当日净值涨跌幅；
- **QDII**（000834 / 017641）→ 美股指数最近一次收盘涨跌（14:30 时美股未开盘），
  标注美股收盘时间。

数据源只有新浪行情 `hq.sinajs.cn`（GBK 编码，需要 Referer），一次批量请求搞定；
基金中文名走东财 `FundMNFInfo`（命名失败退化为代码，不影响涨跌幅）。

用法：
    python scripts/intraday_snapshot.py --email            # 取行情并邮件发送
    python scripts/intraday_snapshot.py                     # 只打印 + 落盘，不发邮件
    python scripts/intraday_snapshot.py --codes 161725,110020 --email
    python scripts/intraday_snapshot.py --force --email     # 忽略交易日检查

退出码（供 cron 判断）：0 正常（含非交易日跳过）；1 取不到任何行情或邮件失败。
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import re
import sys
import unicodedata
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _PROJECT_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

#: 默认基金列表 —— 必须与 `scripts/daily_analysis.py` 的 DEFAULT_FUND_CODES 一致
#: （`tests/test_intraday_snapshot.py` 会断言两者相同，防止漂移）。
DEFAULT_FUND_CODES = ["161725", "110020", "000834", "017641", "012761", "012734"]

SINA_URL = "https://hq.sinajs.cn/list={symbols}"
SINA_HEADERS = {
    "Referer": "https://finance.sina.com.cn",
    "User-Agent": "Mozilla/5.0 (compatible; ifa-intraday/1.0)",
}
FUND_NAME_URL = (
    "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNFInfo"
    "?pageIndex=1&pageSize=50&plat=Android&appType=ttjj&product=EFund&Version=1"
    "&deviceid=ifa-intraday&Fcodes={codes}"
)

#: 基金代码 → (新浪行情代码, 参考标的说明, 口径类型)。
#: 新浪没有中证人工智能主题指数（930713），用其场内 ETF（159819）代理；
#: QDII 用美股指数（gb_ndx = 纳斯达克100，gb_inx = 标普500）。
INDEX_PROXIES: dict[str, tuple[str, str, str]] = {
    "161725": ("sz161725", "场内实时", "exchange"),
    "110020": ("sh000300", "沪深300", "index"),
    "012761": ("sh000015", "红利指数", "index"),
    "012734": ("sz159819", "中证人工智能ETF", "index"),
    "000834": ("gb_ndx", "纳斯达克100", "us"),
    "017641": ("gb_inx", "标普500", "us"),
}

KIND_LABELS = {"exchange": "场内实时", "index": "指数参考", "us": "美股收盘"}

#: 与 notify/email.py 保持一致的字体栈。
_FONT_STACK = (
    "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,"
    "'PingFang SC','Microsoft YaHei',sans-serif"
)

#: A 股习惯：涨红跌绿（与 notify/email.py 的评级配色无关，这里是涨跌幅）。
_UP_COLOR = "#d0021b"
_DOWN_COLOR = "#0a8f3c"
_MUTED_COLOR = "#888"

_SINA_LINE = re.compile(r'var hq_str_([a-z0-9_]+)="([^"]*)";')
_TIME_FIELD = re.compile(r"^\d{2}:\d{2}:\d{2}$")


@dataclass(frozen=True)
class Quote:
    """一条行情：名称、价格/点位、涨跌幅、数据时间与类型。"""

    symbol: str
    name: str
    price: float | None
    pct: float | None
    asof: str
    kind: str


def _to_float(raw: str) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def parse_sina_payload(text: str) -> dict[str, Quote]:
    """解析新浪 `hq.sinajs.cn` 批量返回，返回 {行情代码: Quote}。

    避免依赖具体字段下标：A股/指数行用「倒数第三、第二个字段 = 日期、时间」，
    美股行（`gb_*`）字段结构不同，用「名称, 最新价, 涨跌幅, 时间」前四位。
    空行（代码不存在）直接跳过 —— 调用方据此显示「无盘中数据」。
    """
    quotes: dict[str, Quote] = {}
    for match in _SINA_LINE.finditer(text):
        symbol, raw = match.group(1), match.group(2)
        fields = raw.split(",")
        if len(fields) < 5 or not fields[0].strip():
            continue
        try:
            if symbol.startswith("gb_"):
                price = _to_float(fields[1])
                pct = _to_float(fields[2])
                asof = fields[3][5:16]  # "2026-12-03 06:28:00" → "12-03 06:28"
                kind = "us"
            else:
                if len(fields) < 4:
                    continue
                prev_close = _to_float(fields[2])
                current = _to_float(fields[3])
                if prev_close is None or current is None or prev_close == 0:
                    continue
                price = current
                pct = (current - prev_close) / prev_close * 100
                # A股/指数行末尾是「...,日期,时间,状态,」；从尾部找 HH:MM:SS 字段更稳。
                asof = next((field for field in reversed(fields) if _TIME_FIELD.match(field)), "")[:5]
                kind = "index"
        except (IndexError, ValueError):  # pragma: no cover - 上游格式漂移时降级
            logger.warning("行情行解析失败，跳过: %s", raw[:60])
            continue
        quotes[symbol] = Quote(
            symbol=symbol,
            name=fields[0].strip(),
            price=price,
            pct=pct,
            asof=asof,
            kind=kind,
        )
    return quotes


def candidate_symbols(fund_codes: list[str]) -> list[str]:
    """批量请求用到的全部行情代码：已登记的直接用，未登记的同时试沪/深两个前缀。"""
    symbols: list[str] = []
    for code in fund_codes:
        mapped = INDEX_PROXIES.get(code)
        if mapped:
            symbols.append(mapped[0])
        else:
            symbols.extend([f"sh{code}", f"sz{code}"])
    return list(dict.fromkeys(symbols))


def fetch_sina_quotes(symbols: list[str], timeout: float = 10.0) -> dict[str, Quote]:
    """拉取新浪行情并解析；网络失败抛异常，由调用方决定退出码。"""
    if not symbols:
        return {}
    url = SINA_URL.format(symbols=",".join(symbols))
    request = urllib.request.Request(url, headers=SINA_HEADERS)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read().decode("gbk", errors="replace")
    return parse_sina_payload(payload)


def fetch_fund_names(fund_codes: list[str], timeout: float = 10.0) -> dict[str, str]:
    """拉取基金中文名（东财 FundMNFInfo）；失败只告警，返回空 dict。"""
    if not fund_codes:
        return {}
    url = FUND_NAME_URL.format(codes=",".join(fund_codes))
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001 - 名称缺失不影响涨跌数据
        logger.warning("基金名称获取失败（不影响涨跌幅）: %s", exc)
        return {}
    names: dict[str, str] = {}
    for item in data.get("Datas") or []:
        code = str(item.get("FCODE") or "").strip()
        name = str(item.get("SHORTNAME") or "").strip()
        if code and name:
            names[code] = name
    return names


def build_rows(
    fund_codes: list[str],
    quotes: dict[str, Quote],
    names: dict[str, str] | None = None,
) -> list[dict]:
    """把行情映射回基金维度：{代码, 名称, 涨跌幅, 价格, 时间, 口径, 参考标的}。

    未登记在 INDEX_PROXIES 的代码按「场内品种」处理（试沪/深前缀）；
    两种都取不到时涨跌幅留空，正文显示「无盘中数据」而不是编一个 0。
    """
    name_map = names or {}
    rows: list[dict] = []
    for code in fund_codes:
        symbol, label, kind = INDEX_PROXIES.get(code, ("", "", ""))
        quote = quotes.get(symbol) if symbol else None
        if quote is None:
            for candidate in (f"sh{code}", f"sz{code}"):
                if quotes.get(candidate):
                    symbol, label, kind, quote = candidate, "场内实时", "exchange", quotes[candidate]
                    break
        if quote is None:
            rows.append(
                {
                    "code": code,
                    "name": name_map.get(code) or "-",
                    "pct": None,
                    "price": None,
                    "asof": "",
                    "label": "无盘中数据",
                    "kind": "",
                }
            )
            continue
        rows.append(
            {
                "code": code,
                "name": name_map.get(code) or quote.name or "-",
                "pct": quote.pct,
                "price": quote.price,
                "asof": quote.asof,
                "label": label,
                "kind": kind,
            }
        )
    return rows


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def _format_pct(value: float | None) -> str:
    return "-" if value is None else f"{value:+.2f}%"


DATA_TIME_LINE = "数据时间: A股为盘中实时；QDII 为美股最近一次收盘（14:30 时美股未开盘）"
NOTE_LINES = (
    "场内 ETF/LOF 为真实成交价涨跌幅；场外指数联接基金没有官方盘中净值，"
    "上表取的是其跟踪指数/对应场内 ETF 的实时涨跌（标注「指数参考」），"
    "与晚间公布的当日净值涨跌幅会有小幅差异，仅供参考。",
)
DISCLAIMER = "本邮件由 IFA 自动生成（14:30 盘中快照），不构成投资建议。"
HEADERS = ("代码", "基金名称", "今日涨跌", "参考标的", "口径", "时间")


def _row_cells(row: dict) -> dict:
    """一行在正文里的展示值 —— 纯文本与 HTML 共用，避免两版口径不一致。"""
    pct_value = row.get("pct")
    price = row.get("price")
    kind = str(row.get("kind") or "")
    if pct_value is None or price is None:
        reference = "-"
    elif kind == "exchange":
        reference = f"现价 {price:.4f}"
    else:
        reference = f"{row.get('label') or ''} {price:.2f}".strip()
    return {
        "code": str(row.get("code") or "-"),
        "name": str(row.get("name") or "-"),
        "pct": _format_pct(pct_value),
        "pct_value": pct_value,
        "reference": reference,
        "kind": KIND_LABELS.get(kind, str(row.get("label") or "-")),
        "asof": str(row.get("asof") or "-"),
    }


def _proxy_count(rows: list[dict]) -> int:
    return sum(1 for row in rows if row.get("pct") is not None and row.get("kind") in {"index", "us"})


def build_report(rows: list[dict], now: datetime) -> tuple[str, str]:
    """组装 (主题, 纯文本正文)。

    纯文本版给不支持 HTML 的客户端兜底（等宽对齐全靠空格，QQ 邮箱这类用比例字体
    渲染的客户端会散架）；正常客户端走 `build_html_body()` 的真表格。
    """
    subject = f"[IFA] {now:%Y-%m-%d} {now:%H:%M} 盘中涨跌快照（{len(rows)} 只）"
    table = [
        [cells["code"], cells["name"], cells["pct"], cells["reference"], cells["kind"], cells["asof"]]
        for cells in (_row_cells(row) for row in rows)
    ]

    widths = [_display_width(header) for header in HEADERS]
    for row in table:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], _display_width(cell))
    lines = ["  ".join(_pad(header, widths[index]) for index, header in enumerate(HEADERS))]
    lines.append("  ".join("-" * width for width in widths))
    lines.extend("  ".join(_pad(cell, widths[index]) for index, cell in enumerate(row)) for row in table)

    body_parts = [f"IFA 盘中涨跌快照 — {now:%Y-%m-%d} {now:%H:%M}", DATA_TIME_LINE, "", *lines, "", "说明:"]
    body_parts.extend(f"  {note}" for note in NOTE_LINES)
    if proxy_count := _proxy_count(rows):
        body_parts.append(f"  本次 {proxy_count} 只基金使用参考口径。")
    body_parts.extend(["", DISCLAIMER])
    return subject, "\n".join(body_parts)


def build_html_body(rows: list[dict], now: datetime) -> str:
    """HTML 正文：真表格 + 涨红跌绿 + 说明。

    邮件客户端用 HTML 而不是纯文本，列宽由表格决定，不会再出现「空格对齐被比例
    字体吃掉」的问题；表头用 `white-space:nowrap` 防止窄屏折行。
    """

    def cell(tag: str, text: str, *, align: str = "left", color: str | None = None, mono: bool = False) -> str:
        styles = ["padding:6px 10px", f"text-align:{align}"]
        styles.append("white-space:nowrap" if tag == "th" else "border-top:1px solid #eceef1")
        if tag == "th":
            styles += ["background:#f4f5f7", "font-weight:600"]
        if color:
            styles.append(f"color:{color}")
        if mono:
            styles.append("font-family:Consolas,Menlo,monospace")
        return f'<{tag} style="{";".join(styles)}">{html.escape(text)}</{tag}>'

    head = "".join(cell("th", header, align="right" if header == "今日涨跌" else "left") for header in HEADERS)
    body_rows: list[str] = []
    for row in rows:
        cells = _row_cells(row)
        pct_value = cells["pct_value"]
        color = _MUTED_COLOR if pct_value is None else (_UP_COLOR if pct_value >= 0 else _DOWN_COLOR)
        body_rows.append(
            "<tr>"
            + cell("td", cells["code"], mono=True)
            + cell("td", cells["name"])
            + cell("td", cells["pct"], align="right", color=color)
            + cell("td", cells["reference"])
            + cell("td", cells["kind"])
            + cell("td", cells["asof"], color=_MUTED_COLOR)
            + "</tr>"
        )

    notes = "".join(f"<li>{html.escape(note)}</li>" for note in NOTE_LINES)
    if proxy_count := _proxy_count(rows):
        notes += f"<li>本次 {proxy_count} 只基金使用参考口径。</li>"
    table = (
        '<table border="0" cellspacing="0" cellpadding="6" '
        'style="border-collapse:collapse;font-size:13px;margin:8px 0">'
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"
    )
    return "\n".join(
        [
            f'<div style="font-family:{_FONT_STACK};font-size:14px;color:#222;line-height:1.6">',
            f'<h2 style="margin:0 0 6px">IFA 盘中涨跌快照 — {now:%Y-%m-%d} {now:%H:%M}</h2>',
            f'<p style="margin:0 0 4px;color:#666">{html.escape(DATA_TIME_LINE)}</p>',
            table,
            '<p style="margin:10px 0 4px;color:#666;font-size:13px">说明:</p>',
            f'<ul style="margin:0 0 0 -16px;color:#666;font-size:13px">{notes}</ul>',
            '<hr style="border:none;border-top:1px solid #ddd;margin:14px 0">',
            f'<p style="margin:0;color:#888;font-size:12px">{html.escape(DISCLAIMER)}</p>',
            "</div>",
        ]
    )


def is_trading_session_today(force: bool = False) -> bool:
    """今天是否该跑：周末直接跳过；交易日历取不到时按「工作日就跑」处理。

    与 daily_analysis 相反（那边失败视为非交易日，因为一次分析很贵）；
    这里一条快照很便宜，漏一天的代价比多跑一次大。
    """
    if force:
        return True
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    try:
        from ifa.dataflows.a_share_common import is_trade_date

        return is_trade_date(now.strftime("%Y-%m-%d"))
    except Exception as exc:  # noqa: BLE001 - 日历不可用时按工作日兜底
        logger.warning("交易日历获取失败（%s），按工作日继续执行", exc)
        return True


def save_snapshot(body: str, now: datetime) -> Path:
    """落盘一份纯文本快照，便于事后核对「当时看到的是什么」。"""
    directory = _PROJECT_ROOT / "local_data" / "intraday"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{now:%Y-%m-%d_%H%M}.txt"
    path.write_text(body, encoding="utf-8")
    return path


def send_snapshot_email(subject: str, body: str, html_body: str | None = None) -> None:
    """发送快照邮件；配置缺失或发送失败抛异常（cron 需要非零退出码）。"""
    from ifa.default_config import build_runtime_config
    from ifa.notify.email import EmailConfig, EmailConfigError, send_email

    config = EmailConfig.from_config(build_runtime_config())
    if config is None:
        raise EmailConfigError(
            "未配置邮件通知：--email 需要 smtp_host / smtp_recipients / smtp_sender"
            "（用 ifa config 写入，或设置 IFA_SMTP_* / IFA_EMAIL_TO 环境变量）。"
        )
    send_email(subject, body, config=config, html_body=html_body)
    logger.info(
        "快照邮件已发送至 %s（纯文本 %d 字符 / HTML %d 字符）",
        ", ".join(config.recipients),
        len(body),
        len(html_body or ""),
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="取盘中涨跌幅并可选邮件发送")
    parser.add_argument("--codes", help="逗号分隔的基金代码（默认与日报相同的 6 只）")
    parser.add_argument("--email", action="store_true", help="发送邮件（复用 IFA_SMTP_* 配置）")
    parser.add_argument("--force", action="store_true", help="忽略交易日检查")
    parser.add_argument("--timeout", type=float, default=10.0, help="单个 HTTP 请求超时秒数")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # 必须显式加载 .env（与 CLI / 其它脚本一致）：cron 的 CWD 不是仓库根时，
    # 光靠 build_runtime_config() 读不到 IFA_SMTP_* —— 不发信还静默成功。
    from ifa.env_loader import load_env_files

    load_env_files()

    if not is_trading_session_today(force=args.force):
        logger.info("今天不是交易日，跳过盘中快照")
        return 0

    fund_codes = [item.strip() for item in (args.codes or "").split(",") if item.strip()] or list(DEFAULT_FUND_CODES)
    now = datetime.now()

    try:
        quotes = fetch_sina_quotes(candidate_symbols(fund_codes), timeout=args.timeout)
    except Exception as exc:  # noqa: BLE001 - 行情取不到就是失败退出
        logger.error("行情获取失败: %s", exc)
        return 1

    names = fetch_fund_names(fund_codes, timeout=args.timeout)
    rows = build_rows(fund_codes, quotes, names)
    if not any(row.get("pct") is not None for row in rows):
        logger.error("没有取到任何涨跌幅数据（行情源可能被限流），稍后重试或检查网络")
        return 1

    subject, body = build_report(rows, now)
    html_body = build_html_body(rows, now)
    logger.info("\n%s", body)
    path = save_snapshot(body, now)
    logger.info("快照已落盘: %s", path)

    if args.email:
        try:
            send_snapshot_email(subject, body, html_body)
        except Exception as exc:  # noqa: BLE001 - 发信失败必须让 cron 知道
            logger.error("快照邮件发送失败: %s", exc)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
