import hashlib
import uuid
from urllib.parse import urlencode

import httpx
import jwt
import numpy as np

from config import UNIT, UPBIT_ACCESS_KEY, UPBIT_REST_URL, UPBIT_SECRET_KEY


def round_to_upbit_tick(price: float, side: str) -> float:
    """
    업비트 KRW 마켓 일반 호가 단위 보정.
    매수(bid)는 보수적으로 내림, 매도(ask)는 보수적으로 올림.
    """
    if price >= 2_000_000:
        tick = 1000.0
    elif price >= 1_000_000:
        tick = 500.0
    elif price >= 500_000:
        tick = 100.0
    elif price >= 100_000:
        tick = 50.0
    elif price >= 10_000:
        tick = 50.0
    elif price >= 1_000:
        tick = 5.0
    elif price >= 100:
        tick = 1.0
    elif price >= 10:
        tick = 0.1
    else:
        tick = 0.01

    steps = price / tick
    if side == "bid":
        return round(np.floor(steps) * tick, 4)
    return round(np.ceil(steps) * tick, 4)


def make_upbit_headers(query_params: dict | None = None) -> dict:
    if not UPBIT_ACCESS_KEY or not UPBIT_SECRET_KEY:
        raise RuntimeError(".env에 UAK(UPBIT_ACCESS_KEY) 또는 USK(UPBIT_SECRET_KEY)가 설정되지 않았습니다.")

    payload: dict = {
        "access_key": UPBIT_ACCESS_KEY,
        "nonce": str(uuid.uuid4()),
    }
    if query_params:
        query_string = urlencode(query_params).encode("utf-8")
        m = hashlib.sha512()
        m.update(query_string)
        payload["query_hash"] = m.hexdigest()
        payload["query_hash_alg"] = "SHA512"

    token = jwt.encode(payload, UPBIT_SECRET_KEY, algorithm="HS256")
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return {"Authorization": f"Bearer {token}"}


async def fetch_past_19_closes(client: httpx.AsyncClient, market: str) -> list[float]:
    url = f"{UPBIT_REST_URL}/v1/candles/minutes/{UNIT}"
    resp = await client.get(url, params={"market": market, "count": 20}, timeout=5.0)
    resp.raise_for_status()
    candles = resp.json()
    return [float(c["trade_price"]) for c in reversed(candles[1:20])]

async def fetch_latest_20_candles(client: httpx.AsyncClient, market: str) -> list[dict]:
    ''' 
        매수 주문이 1분 안에 체결되지 않았을 때(t+1 시점) 최신 볼린저 밴드·시그마를 다시 계산
    '''
    url = f"{UPBIT_REST_URL}/v1/candles/minutes/{UNIT}"
    resp = await client.get(url, params={"market": market, "count": 20}, timeout=5.0)
    resp.raise_for_status()
    return resp.json()

async def get_krw_balance(client: httpx.AsyncClient) -> float:
    headers = make_upbit_headers()
    resp = await client.get(f"{UPBIT_REST_URL}/v1/accounts", headers=headers, timeout=5.0)
    resp.raise_for_status()
    for acct in resp.json():
        if acct.get("currency") == "KRW":
            return float(acct.get("balance", 0.0))
    return 0.0


async def place_limit_order(client: httpx.AsyncClient, market: str, side: str, price: float, volume: float) -> dict:
    """
    업비트 지정가 주문:
    - side="bid": 매수 (price=주문단가, volume=주문수량)
    - side="ask": 매도 (price=주문단가, volume=매도수량)
    """
    price_str = f"{int(price)}" if float(price).is_integer() else f"{price:.8f}".rstrip("0").rstrip(".")
    params = {
        "market": market,
        "side": side,
        "ord_type": "limit",
        "price": price_str,
        "volume": f"{volume:.8f}".rstrip("0").rstrip("."),
    }
    headers = make_upbit_headers(params)
    resp = await client.post(f"{UPBIT_REST_URL}/v1/orders", params=params, headers=headers, timeout=5.0)
    resp.raise_for_status()
    return resp.json()


async def get_order_detail(client: httpx.AsyncClient, order_uuid: str) -> dict:
    params = {"uuid": order_uuid}
    headers = make_upbit_headers(params)
    resp = await client.get(f"{UPBIT_REST_URL}/v1/order", params=params, headers=headers, timeout=5.0)
    resp.raise_for_status()
    return resp.json()


def calc_avg_executed_price(order_data: dict, fallback_price: float) -> float:
    trades = order_data.get("trades") or []
    total_funds = 0.0
    total_vol = 0.0
    for tr in trades:
        p = float(tr.get("price", 0.0))
        v = float(tr.get("volume", 0.0))
        total_funds += p * v
        total_vol += v
    if total_vol > 0:
        return total_funds / total_vol
    if order_data.get("price"):
        return float(order_data["price"])
    return fallback_price

async def cancel_order(client: httpx.AsyncClient, order_uuid: str) -> dict:
    params = {"uuid": order_uuid}
    headers = make_upbit_headers(params)
    resp = await client.delete(f"{UPBIT_REST_URL}/v1/order", params=params, headers=headers, timeout=5.0)
    resp.raise_for_status()
    return resp.json()