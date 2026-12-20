#!/usr/bin/env python3
"""Fetch public website KRW->BDT remittance rates (per 100,000 BDT).

Sources (public calculators, no login):
- Hanpass: app.hanpass.com get-cost
- E9Pay: e9pay.co.kr calcExchangeRate (reverse mode)
- GmoneyTrans: mapi.gmoneytrans.net ajx_calcRate

On failure for a company, keep its previous entry from rates.json so the
app never shows an empty box.
"""
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "rates.json")
UA = {"User-Agent": "Mozilla/5.0 (PayBook rate checker)"}
BASE_BDT = 100000


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def open_req(opener, url, data=None, headers=None, timeout=25):
    h = dict(UA)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    return opener.open(req, timeout=timeout)


def with_retries(fn, tries=3):
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            if i < tries - 1:
                time.sleep(3 * (i + 1))
    raise last


def fetch_hanpass():
    payload = {
        "inputAmount": str(BASE_BDT),
        "inputCurrencyCode": "BDT",
        "fromCurrencyCode": "KRW",
        "toCurrencyCode": "KRW",
        "toCountryCode": "BD",
        "memberSeq": "1",
        "remittanceOption": "BANK_TRANSFER",
        "lang": "en",
    }
    opener = urllib.request.build_opener()

    def go():
        r = open_req(
            opener,
            "https://app.hanpass.com/app/v1/remittance/get-cost",
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Accept-Language": "en",
                "Origin": "https://www.hanpass.com",
                "Referer": "https://www.hanpass.com/en",
            },
        )
        d = json.load(r)
        krw = float(d["depositAmount"])
        if not (500000 < krw < 3000000):
            raise ValueError(f"Hanpass implausible {krw}")
        return {"krw_per_100k_bdt": round(krw), "fee_krw": int(d.get("transferFee") or 0)}

    return with_retries(go)


def fetch_e9pay():
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def go():
        open_req(opener, "https://www.e9pay.co.kr/").read()
        params = {
            "DEFRAY_AMOUNT": BASE_BDT,
            "SEND_NATN_COD": "BD09",
            "CRNCY_COD": "BDT",
            "RCVER_EXPECT_NATN_COD": "KR",
            "RCVER_EXPECT_CRNCY_COD": "KRW",
            "SIMULATION_YN": "Y",
            "OVSE_FEE_PROMOTION_YN": "N",
            "TOGGLE": "",
            "LANG_COD": "",
        }
        r = open_req(
            opener,
            "https://www.e9pay.co.kr/cmm/calcExchangeRate.do",
            data=urllib.parse.urlencode(params).encode(),
            headers={
                "Referer": "https://www.e9pay.co.kr/",
                "X-Requested-With": "XMLHttpRequest",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
        )
        d = json.load(r)
        if d.get("responseCode") != "S":
            raise ValueError(f"E9Pay {d.get('responseMsg')}")
        inner = json.loads(d["data"])
        krw = float(inner["DEFRAY_AMOUNT"])
        if not (500000 < krw < 3000000):
            raise ValueError(f"E9Pay implausible {krw}")
        return {"krw_per_100k_bdt": round(krw), "fee_krw": 5000}

    return with_retries(go)


def fetch_gmoney():
    opener = urllib.request.build_opener()
    q = urllib.parse.urlencode(
        {
            "receive_amount": BASE_BDT,
            "payout_country": "Bangladesh",
            "total_collected": "",
            "payment_type": "Bank Account",
            "currencyType": "BDT",
        }
    )

    def go():
        r = open_req(
            opener,
            "https://mapi.gmoneytrans.net/exratenew1/ajx_calcRate.asp?" + q,
            data=b"x=1",
            headers={
                "Referer": "https://mapi.gmoneytrans.net/exratenew1/Default.asp?country=bangladesh",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        text = r.read().decode("utf-8", "ignore")
        fields = dict(re.findall(r"(\w+)--td_clm--([^<]+?)--td_end--", text))
        krw = float(fields["sendAmount"])
        if not (500000 < krw < 3000000):
            raise ValueError(f"GmoneyTrans implausible {krw}")
        return {
            "krw_per_100k_bdt": round(krw),
            "fee_krw": int(float(fields.get("serviceCharge") or 0)),
        }

    return with_retries(go)


FETCHERS = {
    "Hanpass": fetch_hanpass,
    "E9Pay": fetch_e9pay,
    "GmoneyTrans": fetch_gmoney,
}


def main():
    previous = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                previous = json.load(f).get("companies", {})
        except Exception:
            previous = {}

    companies = {}
    ok = 0
    for name, fn in FETCHERS.items():
        try:
            entry = fn()
            entry["updated_at"] = now_iso()
            entry["source"] = "website"
            companies[name] = entry
            ok += 1
            print(name, entry)
        except Exception as e:  # noqa: BLE001
            print(f"{name} FAILED: {e}", file=sys.stderr)
            if name in previous:
                companies[name] = previous[name]
                print(f"{name} keeping previous {previous[name]}")

    if not companies:
        print("No rates at all; leaving rates.json untouched", file=sys.stderr)
        return 1

    data = {
        "updated_at": now_iso(),
        "base_bdt": BASE_BDT,
        "companies": companies,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"Wrote {OUT} ({ok}/{len(FETCHERS)} fresh)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
