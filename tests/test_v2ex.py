from unittest.mock import MagicMock, patch

from dailycheckin.v2ex.main import V2ex


def make_response(text, url="https://www.v2ex.com/mission/daily", status_code=200):
    resp = MagicMock()
    resp.text = text
    resp.url = url
    resp.status_code = status_code
    return resp


def test_parse_cookie_preserves_equals_padding_and_quotes():
    raw = (
        'PB3_SESSION="2|1:0|10:1796694509|11:PB3_SESSION|56:abc==|sig1"; '
        'A2="2|1:0|10:1796694509|2:A2|48:xyz=|sig2";V2EX_LANG=zhcn;'
    )
    cookies = V2ex.parse_cookie(raw)
    assert cookies["PB3_SESSION"] == '"2|1:0|10:1796694509|11:PB3_SESSION|56:abc==|sig1"'
    assert cookies["A2"] == '"2|1:0|10:1796694509|2:A2|48:xyz=|sig2"'
    assert cookies["V2EX_LANG"] == "zhcn"


def test_parse_cookie_handles_header_prefix_and_escaped_quotes():
    raw = 'Cookie: A2=\\"2|1:0|10:1796694509|2:A2|48:xyz==|sig2\\"\nV2EX_TAB=tech;'
    cookies = V2ex.parse_cookie(raw)
    assert cookies["A2"] == '"2|1:0|10:1796694509|2:A2|48:xyz==|sig2"'
    assert cookies["V2EX_TAB"] == "tech"


def test_parse_cookie_empty_or_invalid():
    assert V2ex.parse_cookie("") == {}
    assert V2ex.parse_cookie("   ;  ") == {}
    assert V2ex({"cookie": ""}).main() == "签到失败: cookie 格式无效或为空"


def test_extract_streak_days_variants():
    assert V2ex._extract_streak_days("<span>已连续登录 878 天</span>") == "已连续登录 878 天"
    assert V2ex._extract_streak_days('<div class="cell">已连续登录 12 天</div>') == "已连续登录 12 天"
    assert V2ex._extract_streak_days('<div class="cell">\n  已连续登录 45 天\n</div>') == "已连续登录 45 天"
    assert (
        V2ex._extract_streak_days(
            '<div class="cell"><span class="gray">已连续登录 <strong>128</strong> 天。</span></div>'
        )
        == "已连续登录 128 天"
    )
    assert V2ex._extract_streak_days('<div class="cell">已连续登录 1,024 天</div>') == "已连续登录 1,024 天"
    assert (
        V2ex._extract_streak_days('<div class="cell">You have logged in for 7 consecutive days</div>')
        == "已连续登录 7 天"
    )
    assert (
        V2ex._extract_streak_days(
            "<div class='cell'>You have got bonus for consecutive <strong>15</strong> days.</div>"
        )
        == "已连续登录 15 天"
    )
    assert V2ex._extract_streak_days('<div class="cell">无天数信息</div>') == "获取连续签到天数失败"


def test_extract_redeem_url_ignores_signout_and_handles_variants():
    signout_only = "<a onclick=\"location.href = '/signout?once=99999';\">登出</a>"
    assert V2ex._extract_redeem_url(signout_only) is None

    html5_btn = (
        '<input type="button" value="领取 X 铜币" onclick="location.href = \'/mission/daily/redeem?once=84830\'">'
    )
    assert V2ex._extract_redeem_url(html5_btn) == "/mission/daily/redeem?once=84830"

    form_html = (
        '<form method="get" action="/mission/daily/redeem"><input type="hidden" name="once" value="ab_123"></form>'
    )
    assert V2ex._extract_redeem_url(form_html) == "/mission/daily/redeem?once=ab_123"


def test_sign_redeem_flow_no_duplicate_once_param():
    unclaimed_html = """
    <html><body>
      <a href="/member/alice" class="top">alice</a>
      <input type="button" class="super normal button" value="领取 X 铜币"
             onclick="location.href = '/mission/daily/redeem?once=84830'">
      <div class="cell">已连续登录 9 天</div>
    </body></html>
    """
    claimed_html = """
    <html><body>
      <a href="/member/alice" class="top">alice</a>
      <div class="message">已成功领取每日登录奖励</div>
      <div class="cell">每日登录奖励已领取</div>
      <div class="cell">
        <span>已连续登录 <strong>10</strong> 天</span>
      </div>
      <input type="button" class="super normal button" value="查看我的账户余额"
             onclick="location.href = '/balance';" />
    </body></html>
    """
    balance_html = """
    <html><body>
      <a href="/member/alice" class="top">alice</a>
      <table>
        <tr>
          <td class="d"><span class="gray">回复主题</span></td>
          <td class="d" style="text-align: right;">200.50</td>
        </tr>
        <tr>
          <td class="d"><span class="gray">20261207 的每日登录奖励 18 铜币</span></td>
          <td class="d" style="text-align: right;">200.50</td>
        </tr>
      </table>
    </body></html>
    """
    session = MagicMock()
    session.get.side_effect = [
        make_response(unclaimed_html, url="https://www.v2ex.com/mission/daily"),
        make_response(claimed_html, url="https://www.v2ex.com/mission/daily"),
        make_response(balance_html, url="https://www.v2ex.com/balance"),
    ]

    result = V2ex.sign(session)
    assert result == [
        {"name": "帐号信息", "value": "alice"},
        {"name": "今日签到", "value": "20261207 的每日登录奖励 18 铜币"},
        {"name": "帐号余额", "value": "200.50"},
        {"name": "签到天数", "value": "已连续登录 10 天"},
    ]

    # Verify redeem request did not duplicate `once` in params
    redeem_call = session.get.call_args_list[1]
    assert redeem_call.kwargs["url"] == "https://www.v2ex.com/mission/daily/redeem?once=84830"
    assert "params" not in redeem_call.kwargs


def test_sign_already_claimed_with_balance_area_fallback():
    claimed_html = """
    <html><body>
      <a href="/member/bob" class="top">bob</a>
      <div id="money">
        <a href="/balance" class="balance_area">
          1 <img src="/static/img/gold@2x.png" alt="G" />
          23 <img src="/static/img/silver@2x.png" alt="S" />
          45 <img src="/static/img/bronze@2x.png" alt="B" />
        </a>
      </div>
      <div class="cell">每日登录奖励已领取</div>
      <div class="cell">已连续登录 5 天</div>
    </body></html>
    """
    session = MagicMock()
    session.get.side_effect = [
        make_response(claimed_html, url="https://www.v2ex.com/mission/daily"),
        make_response("<html><body>每日登录奖励 12 铜币</body></html>", url="https://www.v2ex.com/balance"),
    ]
    result = V2ex.sign(session)
    assert result == [
        {"name": "帐号信息", "value": "bob"},
        {"name": "今日签到", "value": "每日登录奖励 12 铜币"},
        {"name": "帐号余额", "value": "1 金币 23 银币 45 铜币"},
        {"name": "签到天数", "value": "已连续登录 5 天"},
    ]


def test_sign_distinguishes_expired_cookie_2fa_and_cloudflare():
    # Expired cookie redirected to /signin even if /signin returns Cloudflare 403
    session = MagicMock()
    session.get.return_value = make_response(
        "<title>Just a moment...</title>",
        url="https://www.v2ex.com/signin?next=%2Fmission%2Fdaily",
        status_code=403,
    )
    assert V2ex.sign(session) == [{"name": "签到失败", "value": "cookie 可能过期"}]

    # 2FA redirect
    session.get.return_value = make_response(
        '<form action="/2fa"><input name="code"></form>',
        url="https://www.v2ex.com/2fa?next=%2Fmission%2Fdaily",
        status_code=200,
    )
    assert V2ex.sign(session) == [{"name": "签到失败", "value": "需要两步验证，请重新登录并获取 cookie"}]

    # Cloudflare challenge directly on /mission/daily
    session.get.return_value = make_response(
        "<html><head><title>Just a moment...</title></head><body>cf-turnstile</body></html>",
        url="https://www.v2ex.com/mission/daily",
        status_code=403,
    )
    assert V2ex.sign(session) == [{"name": "签到失败", "value": "触发 Cloudflare 或风控验证，请更换代理或稍后重试"}]


def test_sign_reclick_retry_and_unverified_failure():
    unclaimed = '<input type="button" onclick="location.href = \'/mission/daily/redeem?once=111\'">'
    reclick = '<div class="message">请重新点击一次以领取每日登录奖励</div>'
    unclaimed2 = '<input type="button" onclick="location.href = \'/mission/daily/redeem?once=222\'">'
    claimed = (
        '<a href="/member/carl" class="top">carl</a>'
        '<div class="cell">每日登录奖励已领取</div>'
        '<div class="cell">已连续登录 3 天</div>'
    )
    balance = (
        '<td class="d"><span class="gray">每日登录奖励 15 铜币</span></td>'
        '<td class="d" style="text-align: right;">10.00</td>'
    )
    session = MagicMock()
    session.get.side_effect = [
        make_response(unclaimed),
        make_response(reclick),
        make_response(unclaimed2),
        make_response(claimed),
        make_response(balance, url="https://www.v2ex.com/balance"),
    ]
    result = V2ex.sign(session)
    assert result[0] == {"name": "帐号信息", "value": "carl"}
    assert result[3] == {"name": "签到天数", "value": "已连续登录 3 天"}

    # Redeem did not take effect -> must NOT report false success
    session_fail = MagicMock()
    session_fail.get.side_effect = [
        make_response(unclaimed),
        make_response(unclaimed),
        make_response(unclaimed),
    ]
    assert V2ex.sign(session_fail) == [{"name": "签到失败", "value": "签到请求未生效，请稍后重试"}]


def test_main_sends_full_cookie_with_equals_to_session():
    cookie = 'A2="2|1:0|10:1796694509|2:A2|48:abc==|sig"; PB3_SESSION="2|1:0|10:1796694509|11:PB3_SESSION|56:def=|sig2"'
    with patch.object(V2ex, "sign", return_value=[{"name": "签到天数", "value": "已连续登录 1 天"}]) as mock_sign:
        output = V2ex({"cookie": cookie}).main()
        assert output == "签到天数: 已连续登录 1 天"
        session = mock_sign.call_args.kwargs["session"]
        assert session.cookies["A2"] == '"2|1:0|10:1796694509|2:A2|48:abc==|sig"'
        assert session.cookies["PB3_SESSION"] == '"2|1:0|10:1796694509|11:PB3_SESSION|56:def=|sig2"'
