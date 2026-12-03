"""`scripts/intraday_snapshot.py` 的离线测试：只测解析/汇总/文案，不联网。"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "intraday_snapshot.py"
DAILY_SCRIPT_PATH = REPO_ROOT / "scripts" / "daily_analysis.py"

#: 一行 A股指数、一行场内 LOF、一行美股指数、一行空（代码不存在）。
SINA_PAYLOAD = (
    'var hq_str_sh000300="沪深300,4058.4242,4076.0921,4069.1954,4073.3816,4057.9518,0,0,87953373,'
    '229026672214,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,2026-12-03,11:36:00,00,";\n'
    'var hq_str_sz161725="白酒基金,0.587,0.588,0.588,0.591,0.579,0.588,0.589,24131874,14102456.192,'
    "153500,0.588,370400,0.587,403300,0.586,247100,0.585,411800,0.584,337200,0.589,677800,0.590,"
    '656700,0.59,0,0,0,0,0,0,0,2026-12-03,11:30:00,00,";\n'
    'var hq_str_gb_ndx="纳斯达克100,27367.5556,-0.57,2026-12-03 06:28:00,-156.2125,27374.3067,'
    '27511.2352,27202.1212,0,0,0,0,0";\n'
    'var hq_str_sz000834="";\n'
)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def snap():
    return _load("ifa_intraday_snapshot", SCRIPT_PATH)


class TestParsing:
    def test_a_share_line_pct_and_time(self, snap):
        quotes = snap.parse_sina_payload(SINA_PAYLOAD)
        index_quote = quotes["sh000300"]
        assert index_quote.name == "沪深300"
        assert index_quote.pct == pytest.approx((4069.1954 - 4076.0921) / 4076.0921 * 100)
        assert index_quote.asof == "11:36"

    def test_exchange_traded_lof_pct(self, snap):
        quotes = snap.parse_sina_payload(SINA_PAYLOAD)
        lof = quotes["sz161725"]
        assert lof.pct == pytest.approx(0.0)
        assert lof.price == pytest.approx(0.588)

    def test_us_index_uses_pct_field_and_beijing_time(self, snap):
        quotes = snap.parse_sina_payload(SINA_PAYLOAD)
        us = quotes["gb_ndx"]
        assert us.pct == pytest.approx(-0.57)
        assert us.asof == "12-03 06:28"
        assert us.kind == "us"

    def test_empty_and_broken_lines_are_skipped(self, snap):
        payload = SINA_PAYLOAD + (
            'var hq_str_sh999999="断裂,1.0,0,1.0,1.0,1.0";\n'  # 昨收为 0 → 跳过
        )
        quotes = snap.parse_sina_payload(payload)
        assert "sz000834" not in quotes
        assert "sh999999" not in quotes


class TestRows:
    def test_proxy_mapping_and_unknown_fallback(self, snap):
        quotes = snap.parse_sina_payload(SINA_PAYLOAD)
        rows = snap.build_rows(["161725", "110020", "999999"], quotes, {"161725": "招商中证白酒指数(LOF)A"})
        assert rows[0]["name"] == "招商中证白酒指数(LOF)A"
        assert rows[0]["kind"] == "exchange" and rows[0]["label"] == "场内实时"
        assert rows[1]["kind"] == "index" and rows[1]["label"] == "沪深300"
        assert rows[1]["pct"] is not None
        assert rows[2]["pct"] is None and rows[2]["label"] == "无盘中数据"

    def test_unknown_code_detected_as_exchange_traded(self, snap):
        quotes = {"sh510300": snap.Quote("sh510300", "沪深300ETF", 4.144, 0.5, "14:30", "index")}
        rows = snap.build_rows(["510300"], quotes)
        assert rows[0]["kind"] == "exchange"
        assert rows[0]["pct"] == pytest.approx(0.5)

    def test_candidate_symbols_dedup_and_unknown_prefixes(self, snap):
        symbols = snap.candidate_symbols(["161725", "161725", "999999"])
        assert symbols == ["sz161725", "sh999999", "sz999999"]


class TestReport:
    def test_subject_and_table(self, snap):
        quotes = snap.parse_sina_payload(SINA_PAYLOAD)
        rows = snap.build_rows(["161725", "110020", "999999"], quotes)
        subject, body = snap.build_report(rows, datetime(2026, 12, 3, 14, 30))
        assert subject == "[IFA] 2026-12-03 14:30 盘中涨跌快照（3 只）"
        assert "IFA 盘中涨跌快照 — 2026-12-03 14:30" in body
        assert "今日涨跌" in body and "参考标的" in body
        assert "+0.00%" in body and "-0.17%" in body
        # 缺数据的基金显示 '-'，不能编一个 0
        assert "999999" in body and "无盘中数据" in body
        assert "本次 1 只基金使用参考口径。" in body
        assert "不构成投资建议" in body

    def test_cjk_columns_aligned(self, snap):
        quotes = snap.parse_sina_payload(SINA_PAYLOAD)
        rows = snap.build_rows(["161725", "110020"], quotes)
        _subject, body = snap.build_report(rows, datetime(2026, 12, 3, 14, 30))
        lines = body.splitlines()
        start = next(index for index, line in enumerate(lines) if "代码" in line)
        table_lines = lines[start : start + 4]  # 表头 + 分隔线 + 2 行数据
        assert len(table_lines) == 4
        widths = {snap._display_width(line) for line in table_lines}
        assert len(widths) == 1

    def test_missing_price_renders_dash(self, snap):
        rows = [
            {"code": "1", "name": "无数据", "pct": None, "price": None, "asof": "", "label": "无盘中数据", "kind": ""}
        ]
        _subject, body = snap.build_report(rows, datetime(2026, 12, 3, 14, 30))
        assert "无盘中数据" in body
        assert "参考标的" in body

    def test_html_body_uses_real_table_and_escapes(self, snap):
        """纯文本靠空格对齐会被比例字体打散，HTML 版必须是真表格。"""
        rows = [
            {
                "code": "161725",
                "name": "白酒<b>x</b>",
                "pct": 1.23,
                "price": 0.588,
                "asof": "14:30",
                "label": "场内实时",
                "kind": "exchange",
            },
            {
                "code": "999999",
                "name": "无数据",
                "pct": None,
                "price": None,
                "asof": "",
                "label": "无盘中数据",
                "kind": "",
            },
        ]
        html_body = snap.build_html_body(rows, datetime(2026, 12, 3, 14, 30))
        assert "<table" in html_body and "今日涨跌" in html_body
        assert "<b>" not in html_body and "&lt;b&gt;" in html_body
        assert "+1.23%" in html_body
        assert snap._UP_COLOR in html_body  # 涨 = 红
        assert snap._MUTED_COLOR in html_body  # 缺数据 = 灰
        assert "不构成投资建议" in html_body

    def test_html_body_marks_decline_green(self, snap):
        rows = [
            {
                "code": "012734",
                "name": "AI 联接",
                "pct": -0.42,
                "price": 1.44,
                "asof": "14:30",
                "label": "中证人工智能ETF",
                "kind": "index",
            }
        ]
        html_body = snap.build_html_body(rows, datetime(2026, 12, 3, 14, 30))
        assert snap._DOWN_COLOR in html_body
        assert "本次 1 只基金使用参考口径。" in html_body


class TestGuards:
    def test_weekend_is_skipped_without_network(self, snap, monkeypatch):
        class Saturday(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 10, 10, 14, 30)  # 周六

        monkeypatch.setattr(snap, "datetime", Saturday)
        assert snap.is_trading_session_today() is False
        assert snap.is_trading_session_today(force=True) is True

    def test_default_codes_match_daily_analysis(self, snap):
        """两个脚本的默认基金列表必须一致，否则盘中快照和日报看的不是同一批基金。"""
        daily = _load("ifa_daily_analysis", DAILY_SCRIPT_PATH)
        assert snap.DEFAULT_FUND_CODES == daily.DEFAULT_FUND_CODES

    def test_email_without_config_raises(self, snap, monkeypatch):
        from ifa.notify.email import EmailConfigError

        monkeypatch.setattr("ifa.default_config.build_runtime_config", lambda: {})
        with pytest.raises(EmailConfigError):
            snap.send_snapshot_email("主题", "正文")

    def test_email_passes_html_body(self, snap, monkeypatch):
        """HTML 版必须真的传给 send_email，否则 QQ 邮箱又只能看到被压扁的纯文本。"""
        captured: dict = {}

        def fake_send(subject, body, *, config, attachments=(), html_body=None):
            captured.update(subject=subject, body=body, html_body=html_body, recipients=config.recipients)
            return 1

        monkeypatch.setattr(
            "ifa.default_config.build_runtime_config",
            lambda: {
                "smtp_host": "smtp.example.com",
                "smtp_recipients": ["a@example.com"],
                "smtp_sender": "a@example.com",
            },
        )
        monkeypatch.setattr("ifa.notify.email.send_email", fake_send)
        snap.send_snapshot_email("主题", "纯文本", "<table></table>")
        assert captured["html_body"] == "<table></table>"
        assert captured["recipients"] == ("a@example.com",)

    def test_main_loads_dotenv_before_anything_else(self, snap, monkeypatch):
        """cron 的 CWD 不在仓库根时，必须显式 load_env_files() 才读得到 IFA_SMTP_*。"""
        calls: list[int] = []
        monkeypatch.setattr("ifa.env_loader.load_env_files", lambda: calls.append(1))
        monkeypatch.setattr(snap, "is_trading_session_today", lambda force=False: False)
        assert snap.main(["--email"]) == 0
        assert calls == [1]
