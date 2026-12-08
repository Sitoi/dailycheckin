import json
import os
import re
from urllib.parse import urlparse

import requests
import urllib3

from dailycheckin import CheckIn

urllib3.disable_warnings()


class V2ex(CheckIn):
    name = "V2EX 论坛"

    BASE_URL = "https://www.v2ex.com"
    MISSION_DAILY_URL = f"{BASE_URL}/mission/daily"
    BALANCE_URL = f"{BASE_URL}/balance"
    TIMEOUT = 20

    CLAIMED_MARKERS = (
        "每日登录奖励已领取",
        "登录奖励已领取",
        "已成功领取每日登录奖励",
        "今日的登录奖励已领取",
        "今日登录奖励已领取",
        "daily login reward already redeemed",
        "daily login reward has been claimed",
    )
    RECLICK_MARKERS = ("请重新点击一次以领取每日登录奖励",)
    LOGIN_MARKERS = (
        "你要查看的页面需要先登录",
        "you need to sign in first",
    )
    TWO_FACTOR_MARKERS = (
        "两步验证",
        "two-step verification",
        "two-factor authentication",
    )
    CHALLENGE_MARKERS = (
        "_cf_chl_opt",
        "cf-browser-verification",
        "cf-turnstile",
        "just a moment...",
        "attention required! | cloudflare",
        "verifying you are human",
        "干净安装的浏览器",
        "clean browser",
    )

    REDEEM_URL_PATTERN = re.compile(r"/mission/daily/redeem\?once=[A-Za-z0-9_%.-]+")
    REDEEM_FORM_PATTERN = re.compile(
        r"""<form\b[^>]*\baction=["']?[^"'\s>]*\/mission\/daily\/redeem[^>]*>[\s\S]*?<\/form>""",
        re.IGNORECASE,
    )
    ONCE_INPUT_PATTERN = re.compile(r"""<input\b[^>]*\bname=["']?once["']?[^>]*>""", re.IGNORECASE)
    INPUT_VALUE_PATTERN = re.compile(r"""\bvalue=["']?([A-Za-z0-9_%.-]+)["']?""", re.IGNORECASE)
    BALANCE_BUTTON_PATTERN = re.compile(
        r"""<input\b[^>]*onclick=["'][^"']*location\.href\s*=\s*['"]/balance['"][^"']*["'][^>]*>""",
        re.IGNORECASE,
    )

    def __init__(self, check_item):
        self.check_item = check_item

    @staticmethod
    def parse_cookie(cookie_str):
        if not cookie_str:
            return {}
        raw = re.sub(r"^cookie\s*:\s*", "", str(cookie_str).strip(), flags=re.IGNORECASE)
        cookies = {}
        for raw_item in re.split(r"[;\r\n]+", raw):
            item = raw_item.strip()
            if not item or "=" not in item:
                continue
            key, value = item.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 4 and value.startswith('\\"') and value.endswith('\\"'):
                value = f'"{value[2:-2]}"'
            if key:
                cookies[key] = value
        return cookies

    @staticmethod
    def _strip_tags(html):
        text = re.sub(r"<[^>]+>", " ", html)
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def _is_challenge_page(cls, response):
        html_lower = response.text.lower()
        if any(marker in html_lower for marker in cls.CHALLENGE_MARKERS):
            return True
        return response.status_code == 403

    @classmethod
    def _is_login_page(cls, response):
        path = urlparse(response.url).path.rstrip("/")
        if path in ("/signin", "/signup"):
            return True
        text_lower = cls._strip_tags(response.text).lower()
        return any(marker in text_lower for marker in cls.LOGIN_MARKERS)

    @classmethod
    def _is_two_factor_page(cls, response):
        path = urlparse(response.url).path.rstrip("/")
        if path == "/2fa" or 'action="/2fa' in response.text or "action='/2fa" in response.text:
            return True
        if cls._extract_redeem_url(response.text) or cls._is_already_claimed(response.text):
            return False
        text_lower = cls._strip_tags(response.text).lower()
        return any(marker in text_lower for marker in cls.TWO_FACTOR_MARKERS)

    @classmethod
    def _is_already_claimed(cls, html):
        text_lower = cls._strip_tags(html).lower()
        if any(marker in text_lower for marker in cls.CLAIMED_MARKERS):
            return True
        return bool(cls.BALANCE_BUTTON_PATTERN.search(html))

    @classmethod
    def _extract_redeem_url(cls, html):
        matched = cls.REDEEM_URL_PATTERN.search(html)
        if matched:
            return matched.group(0).replace("&amp;", "&")
        form_match = cls.REDEEM_FORM_PATTERN.search(html)
        if form_match:
            for input_tag in cls.ONCE_INPUT_PATTERN.findall(form_match.group(0)):
                value_match = cls.INPUT_VALUE_PATTERN.search(input_tag)
                if value_match:
                    return f"/mission/daily/redeem?once={value_match.group(1)}"
        return None

    @classmethod
    def _extract_streak_days(cls, html):
        plain_text = cls._strip_tags(html)
        cn_match = re.search(r"已?连续(?:登录|签到)(?:领取)?\s*(\d[\d,]*)\s*天", plain_text)
        if cn_match:
            return f"已连续登录 {cn_match.group(1)} 天"

        for en_pattern in (
            r"(\d[\d,]*)\s*consecutive\s*days?",
            r"consecutive\s*(\d[\d,]*)\s*days?",
            r"logged\s+in\s+for\s+(\d[\d,]*)\s*days?",
        ):
            en_match = re.search(en_pattern, plain_text, re.IGNORECASE)
            if en_match:
                return f"已连续登录 {en_match.group(1)} 天"

        for cell_content in re.findall(
            r"""<div\b[^>]*class=["'][^"']*\bcell\b[^"']*["'][^>]*>(.*?)</div>""",
            html,
            re.DOTALL | re.IGNORECASE,
        ):
            cell_text = cls._strip_tags(cell_content)
            day_match = re.search(r"(.*?(\d[\d,]*)\s*天)", cell_text)
            if day_match and ("连续" in cell_text or "登录" in cell_text or "签到" in cell_text):
                return day_match.group(1).strip()

        return "获取连续签到天数失败"

    @classmethod
    def _extract_username(cls, *htmls):
        patterns = (
            r"""<a\s+href=["']/member/[^"']+["'][^>]*class=["'][^"']*\btop\b[^"']*["'][^>]*>(.*?)</a>""",
            r"""<a\s+class=["'][^"']*\btop\b[^"']*["'][^>]*href=["']/member/[^"']+["'][^>]*>(.*?)</a>""",
        )
        for html in htmls:
            for pattern in patterns:
                matched = re.search(pattern, html, re.IGNORECASE)
                if matched:
                    name = cls._strip_tags(matched.group(1))
                    if name:
                        return name
        return "用户名获取失败"

    @classmethod
    def _extract_balance_area(cls, *htmls):
        area_pattern = re.compile(
            r"""class=["'][^"']*\bbalance_area\b[^"']*["'][^>]*>(.*?)</(?:a|div)>""",
            re.DOTALL | re.IGNORECASE,
        )
        icon_pattern = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
        alt_pattern = re.compile(r"""\balt=["']?([GSB])["']?""", re.IGNORECASE)
        token_pattern = re.compile(r"(?P<num>\d+(?:\.\d+)?)|\[(?P<alt>[GSB])\]")
        currency_order = (("G", "金币"), ("S", "银币"), ("B", "铜币"))

        for html in htmls:
            area_match = area_pattern.search(html)
            if not area_match:
                continue
            fragment = area_match.group(1)
            marked = icon_pattern.sub(
                lambda m: (
                    f" [{alt_pattern.search(m.group(0)).group(1).upper()}] " if alt_pattern.search(m.group(0)) else " "
                ),
                fragment,
            )
            marked = re.sub(r"<[^>]+>", " ", marked)
            values = {}
            pending_num = ""
            pending_alt = ""
            for matched in token_pattern.finditer(marked):
                if matched.group("num"):
                    num = matched.group("num")
                    if pending_alt:
                        values.setdefault(pending_alt, num)
                        pending_alt = ""
                    else:
                        pending_num = num
                else:
                    alt = matched.group("alt")
                    if pending_num:
                        values.setdefault(alt, pending_num)
                        pending_num = ""
                    else:
                        pending_alt = alt
            parts = [f"{values[key]} {label}" for key, label in currency_order if key in values]
            if parts:
                return " ".join(parts)
        return None

    @classmethod
    def _extract_balance_info(cls, balance_html, *fallback_htmls):
        total_matches = re.findall(
            r"""<td\s+class=["']d["']\s+style=["']text-align:\s*right;?["']>\s*(\d+(?:\.\d+)?)\s*</td>""",
            balance_html,
            re.IGNORECASE,
        )
        if total_matches:
            total = total_matches[0]
        else:
            total = cls._extract_balance_area(balance_html, *fallback_htmls) or "获取失败"

        gray_spans = re.findall(
            r"""<td\s+class=["']d["']>\s*<span\s+class=["']gray["']>(.*?)</span>\s*</td>""",
            balance_html,
            re.DOTALL | re.IGNORECASE,
        )
        today = None
        for span in gray_spans:
            cleaned = cls._strip_tags(span)
            if "每日登录" in cleaned or "daily" in cleaned.lower():
                today = cleaned
                break
        if not today and gray_spans:
            today = cls._strip_tags(gray_spans[0])
        if not today:
            combined = " ".join(cls._strip_tags(h) for h in (balance_html, *fallback_htmls))
            reward_match = re.search(r"(?:已成功领取)?每日登录奖励\s*(\d+(?:\.\d+)?)\s*铜币", combined)
            if reward_match:
                today = f"每日登录奖励 {reward_match.group(1)} 铜币"
            else:
                today = "获取失败"

        username = cls._extract_username(balance_html, *fallback_htmls)
        return username, today, total

    @classmethod
    def _check_access_error(cls, response):
        if cls._is_login_page(response):
            return [{"name": "签到失败", "value": "cookie 可能过期"}]
        if cls._is_two_factor_page(response):
            return [{"name": "签到失败", "value": "需要两步验证，请重新登录并获取 cookie"}]
        if cls._is_challenge_page(response):
            return [{"name": "签到失败", "value": "触发 Cloudflare 或风控验证，请更换代理或稍后重试"}]
        return None

    @classmethod
    def _redeem(cls, session, redeem_url):
        headers = {"Referer": cls.MISSION_DAILY_URL}
        daily_html = ""
        final_url = ""
        for attempt in range(2):
            redeem_resp = session.get(
                url=cls.BASE_URL + redeem_url,
                verify=False,
                headers=headers,
                timeout=cls.TIMEOUT,
            )
            access_error = cls._check_access_error(redeem_resp)
            if access_error:
                return None, access_error
            daily_html = redeem_resp.text
            final_url = redeem_resp.url
            if any(marker in daily_html for marker in cls.RECLICK_MARKERS) and attempt == 0:
                refresh_resp = session.get(url=cls.MISSION_DAILY_URL, verify=False, timeout=cls.TIMEOUT)
                access_error = cls._check_access_error(refresh_resp)
                if access_error:
                    return None, access_error
                daily_html = refresh_resp.text
                final_url = refresh_resp.url
                next_url = cls._extract_redeem_url(daily_html)
                if next_url:
                    redeem_url = next_url
                    continue
            break

        if (
            urlparse(final_url).path.rstrip("/") != "/mission/daily"
            or cls._extract_redeem_url(daily_html) is not None
            or not cls._is_already_claimed(daily_html)
        ):
            verify_resp = session.get(url=cls.MISSION_DAILY_URL, verify=False, timeout=cls.TIMEOUT)
            access_error = cls._check_access_error(verify_resp)
            if access_error:
                return None, access_error
            daily_html = verify_resp.text

        if cls._extract_redeem_url(daily_html) is not None or not cls._is_already_claimed(daily_html):
            return None, [{"name": "签到失败", "value": "签到请求未生效，请稍后重试"}]

        return daily_html, None

    @classmethod
    def sign(cls, session):
        response = session.get(url=cls.MISSION_DAILY_URL, verify=False, timeout=cls.TIMEOUT)
        access_error = cls._check_access_error(response)
        if access_error:
            return access_error

        daily_html = response.text
        redeem_url = cls._extract_redeem_url(daily_html)
        already_claimed = cls._is_already_claimed(daily_html)

        if redeem_url is None and not already_claimed:
            return [{"name": "签到失败", "value": "cookie 可能过期或页面已变更"}]

        if redeem_url is not None:
            daily_html, redeem_error = cls._redeem(session, redeem_url)
            if redeem_error:
                return redeem_error

        balance_resp = session.get(url=cls.BALANCE_URL, verify=False, timeout=cls.TIMEOUT)
        balance_html = balance_resp.text if not cls._check_access_error(balance_resp) else ""
        username, today, total = cls._extract_balance_info(balance_html, daily_html)

        streak = cls._extract_streak_days(daily_html)
        if streak == "获取连续签到天数失败":
            mission_resp = session.get(url=cls.MISSION_DAILY_URL, verify=False, timeout=cls.TIMEOUT)
            if not cls._check_access_error(mission_resp):
                streak = cls._extract_streak_days(mission_resp.text)

        return [
            {"name": "帐号信息", "value": username},
            {"name": "今日签到", "value": today},
            {"name": "帐号余额", "value": total},
            {"name": "签到天数", "value": streak},
        ]

    def main(self):
        cookie = self.parse_cookie(self.check_item.get("cookie", ""))
        if not cookie:
            return "签到失败: cookie 格式无效或为空"
        session = requests.session()
        if self.check_item.get("proxy", ""):
            proxies = {
                "http": self.check_item.get("proxy", ""),
                "https": self.check_item.get("proxy", ""),
            }
            session.proxies.update(proxies)
        requests.utils.add_dict_to_cookiejar(session.cookies, cookie)
        session.headers.update(
            {
                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/87.0.4280.88 Safari/537.36 Edg/87.0.664.66",
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
                "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
            }
        )
        msg = self.sign(session=session)
        msg = "\n".join([f"{one.get('name')}: {one.get('value')}" for one in msg])
        return msg


if __name__ == "__main__":
    with open(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.json"),
        encoding="utf-8",
    ) as f:
        datas = json.loads(f.read())
    _check_item = datas.get("V2EX", [])[0]
    print(V2ex(check_item=_check_item).main())
