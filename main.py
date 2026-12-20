import asyncio
import json
import time
import uuid
from datetime import datetime, timezone

import httpx
import numpy as np
import websockets
from dotenv import load_dotenv

from config import (
    COOLDOWN_SEC,
    DB_FILE,
    FEE_RATE,
    HISTORY_JSON_FILE,
    MARKETS,
    ORDER_AMOUNT_KRW,
    SIGMA_THRESHOLD,
    UNIT,
    UPBIT_WS_URL,
    logger,
)
from data.sqlite_crud import TaskStore
from utils.telegram import send_telegram
from utils.upbit_api import (
    calc_avg_executed_price,
    cancel_order,
    fetch_latest_20_candles,
    fetch_past_19_closes,
    get_krw_balance,
    get_order_detail,
    place_limit_order,
    round_to_upbit_tick,
)

load_dotenv()
MAX_REPRICE_ATTEMPTS = 3  # 1분 미체결 시 최대 주문 정정 횟수

# ---------------- 추후 Agent 판단으로 대체할 훅 ----------------
async def resolve_target_sigma(market: str, side: str, current_sigma: float, context: dict) -> float:
    """
    현재 버전: 3.0 시그마 고정.
    추후 Agent(LLM/정책 엔진)가 시장 상황을 판단해 반환하는 값으로 교체 가능.
    """
    _ = (market, side, current_sigma, context)
    return SIGMA_THRESHOLD

# ---------------- 비동기 체결 감시 및 주문 정정 태스크 ----------------
async def monitor_and_reprice_sell(
    client: httpx.AsyncClient,
    store: TaskStore,
    task: dict,
    initial_uuid: str,
    initial_sigma: float,
    initial_price: float,
    sell_qty: float,
    poll_interval: float = 2.0,
):
    """
    t=0 매도 주문 후 1분(UNIT분) 동안 체결 감시.
    미체결 시 t+1 최신 캔들로 시그마를 재계산하여:
      - 여전히 상단 돌파(+SIGMA_THRESHOLD 이상)이고 손익분기 이상이면 취소 후 새 +3σ 호가로 정정
      - 밴드 내 복귀 또는 손익분기 미달 시 미체결 주문 취소 후 ACTIVE로 복귀
    """
    task_id = task["task_id"]
    market = task["market"]
    buy_price = float(task["buy_price"])

    raw_buy_cost = buy_price * sell_qty
    actual_buy_amount = float(task.get("buy_amount") or raw_buy_cost)
    if actual_buy_amount <= raw_buy_cost * 1.0001:
        unit_buy_cost = buy_price * (1.0 + FEE_RATE)
    else:
        unit_buy_cost = actual_buy_amount / sell_qty
    breakeven_price = unit_buy_cost / (1.0 - FEE_RATE)

    current_uuid = initial_uuid
    current_sigma = initial_sigma
    current_price = initial_price
    polls_per_candle = max(1, int((UNIT * 60) / poll_interval))

    try:
        for attempt in range(MAX_REPRICE_ATTEMPTS + 1):
            for _ in range(polls_per_candle):
                await asyncio.sleep(poll_interval)
                info = await get_order_detail(client, current_uuid)
                state = info.get("state")
                executed_vol = float(info.get("executed_volume", 0.0))

                if state == "done" and executed_vol > 0:
                    sell_price = calc_avg_executed_price(info, current_price)
                    sell_proceeds = sell_price * executed_vol

                    paid_sell_fee = info.get("paid_fee")
                    sell_fee_krw = float(paid_sell_fee) if paid_sell_fee is not None else (sell_proceeds * FEE_RATE)
                    total_sell_krw = sell_proceeds - sell_fee_krw
                    total_buy_krw = unit_buy_cost * executed_vol

                    pnl_krw = total_sell_krw - total_buy_krw
                    pnl_pct = (pnl_krw / total_buy_krw * 100.0) if total_buy_krw > 0 else 0.0
                    outcome = "PROFIT" if pnl_krw >= 0 else "LOSS"

                    await store.update_task(
                        task_id,
                        {
                            "status": "CLOSED",
                            "is_active": 0,
                            "sell_order_uuid": current_uuid,
                            "sell_sigma": current_sigma,
                            "target_sell_price": current_price,
                            "sell_price": sell_price,
                            "sold_at": datetime.now(timezone.utc).isoformat(),
                            "pnl_krw": pnl_krw,
                            "pnl_pct": pnl_pct,
                            "outcome": outcome,
                            "note": f"매도 체결 완료 (정정 {attempt}회)",
                        },
                    )
                    await store.log_order_event(task_id, market, "ask", current_uuid, current_sigma, sell_price, executed_vol, "DONE")
                    logger.info(
                        f"[매도 체결완료] task_id={task_id} | market={market} | 매도시그마={current_sigma:+.2f}σ | "
                        f"매수가={buy_price:,.0f} -> 매도가={sell_price:,.0f} | 실질손익={pnl_krw:+,.2f}원 ({pnl_pct:+.2f}%) | 정정={attempt}회"
                    )
                    msg = (
                        f"💰 <b>[{market}] 매도 체결 완료 ({outcome})</b>\n"
                        f"• Task ID: <code>{task_id}</code>\n"
                        f"• 매수/매도 시그마: {float(task.get('buy_sigma') or 0):+.2f}σ → <b>{current_sigma:+.2f}σ</b> (정정 {attempt}회)\n"
                        f"• 매수가 / 매도가: {buy_price:,.0f}원 → <b>{sell_price:,.0f}원</b>\n"
                        f"• 실질손익(수수료반영): <b>{pnl_krw:+,.2f}원 ({pnl_pct:+.2f}%)</b>"
                    )
                    await send_telegram(client, msg,category="fill")
                    return

                if state == "cancel":
                    await store.update_task(
                        task_id,
                        {"status": "ACTIVE", "is_active": 1, "sell_order_uuid": None, "note": "매도 주문 취소 - ACTIVE 복귀"},
                    )
                    await store.log_order_event(task_id, market, "ask", current_uuid, current_sigma, current_price, executed_vol, "CANCEL")
                    return

            # 1분 경과 후 미체결 -> 기존 매도 주문 취소 시도
            try:
                await cancel_order(client, current_uuid)
            except Exception as ce:
                latest_info = await get_order_detail(client, current_uuid)
                if latest_info.get("state") == "done" and float(latest_info.get("executed_volume", 0.0)) > 0:
                    continue
                logger.warning(f"[매도 주문 취소 실패/재시도] task_id={task_id} | uuid={current_uuid} | {ce}")

            await asyncio.sleep(0.3)
            after_info = await get_order_detail(client, current_uuid)
            if after_info.get("state") == "done" and float(after_info.get("executed_volume", 0.0)) > 0:
                continue

            await store.log_order_event(task_id, market, "ask", current_uuid, current_sigma, current_price, sell_qty, "CANCEL_TIMEOUT_1M")

            if attempt >= MAX_REPRICE_ATTEMPTS:
                await store.update_task(
                    task_id,
                    {"status": "ACTIVE", "is_active": 1, "sell_order_uuid": None, "note": "매도 최대 정정 횟수 초과 - ACTIVE 복귀"},
                )
                logger.info(f"[매도 정정 종료] task_id={task_id} | market={market} | 최대 정정 횟수 초과 -> ACTIVE 복귀")
                return

            # t+1 시점 최신 캔들로 시그마 재계산
            candles = await fetch_latest_20_candles(client, market)
            latest_price = float(candles[0]["trade_price"])
            closes_20 = np.array([float(c["trade_price"]) for c in reversed(candles[:20])], dtype=float)
            mean = closes_20.mean()
            std = closes_20.std(ddof=0)
            new_sigma = ((latest_price - mean) / std) if std > 0 else 0.0

            # 상단 돌파 이탈 시 ACTIVE로 복귀
            if new_sigma < SIGMA_THRESHOLD:
                await store.update_task(
                    task_id,
                    {
                        "status": "ACTIVE",
                        "is_active": 1,
                        "sell_order_uuid": None,
                        "note": f"t+{attempt + 1} 상단 이탈 종료(σ={new_sigma:+.2f}) - ACTIVE 복귀",
                    },
                )
                logger.info(f"[매도 취소-상단종료] task_id={task_id} | market={market} | new_sigma={new_sigma:+.2f}σ -> ACTIVE 복귀")
                return

            target_sigma = await resolve_target_sigma(market, "sell", new_sigma, {"price": latest_price, "mean": mean, "std": std})
            new_sell_price = max(
                round_to_upbit_tick(mean + (target_sigma * std), side="ask"),
                round_to_upbit_tick(latest_price, side="ask"),
            )

            # 손익분기 하한선 미달 시 스킵 후 ACTIVE 복귀
            if new_sell_price <= breakeven_price:
                await store.update_task(
                    task_id,
                    {
                        "status": "ACTIVE",
                        "is_active": 1,
                        "sell_order_uuid": None,
                        "note": f"t+{attempt + 1} 손익분기({breakeven_price:,.0f}) 미달 스킵 - ACTIVE 복귀",
                    },
                )
                logger.info(
                    f"[매도 정정스킵-손실방지] task_id={task_id} | market={market} | "
                    f"new_sell={new_sell_price:,.0f} <= breakeven={breakeven_price:,.0f} -> ACTIVE 복귀"
                )
                return

            new_order = await place_limit_order(client, market, "ask", new_sell_price, sell_qty)
            new_uuid = new_order.get("uuid")

            await store.update_task(
                task_id,
                {
                    "status": "PENDING_SELL",
                    "is_active": 1,
                    "sell_order_uuid": new_uuid,
                    "sell_sigma": new_sigma,
                    "target_sell_price": new_sell_price,
                    "note": f"t+{attempt + 1} 매도 정정 ({current_price:,.0f} -> {new_sell_price:,.0f}원, σ={new_sigma:+.2f})",
                },
            )
            await store.log_order_event(task_id, market, "ask", new_uuid, new_sigma, new_sell_price, sell_qty, "REPLACED")
            logger.info(
                f"[매도 주문정정] task_id={task_id} | market={market} | "
                f"{current_price:,.0f}원 -> {new_sell_price:,.0f}원 | new_sigma={new_sigma:+.2f}σ | uuid={new_uuid}"
            )

            current_uuid = new_uuid
            current_sigma = new_sigma
            current_price = new_sell_price

    except Exception as e:
        logger.error(f"[매도 감시/정정 오류] task_id={task_id} | {e}")

async def monitor_and_reprice_buy(
    client: httpx.AsyncClient,
    store: TaskStore,
    task_id: str,
    market: str,
    initial_uuid: str,
    initial_sigma: float,
    initial_price: float,
    initial_qty: float,
    poll_interval: float = 2.0,
):
    """
    t=0 주문 후 1분(UNIT분) 동안 체결 감시.
    미체결 시 t+1 최신 캔들로 시그마를 재계산하여:
      - 여전히 하단 이탈(-SIGMA_THRESHOLD 이하)이면 기존 주문 취소 후 새 -3σ 호가로 정정 주문
      - 밴드 내 복귀 시 미체결 주문 취소 후 CANCELLED 처리
    """
    current_uuid = initial_uuid
    current_sigma = initial_sigma
    current_price = initial_price
    current_qty = initial_qty
    polls_per_candle = max(1, int((UNIT * 60) / poll_interval))

    try:
        for attempt in range(MAX_REPRICE_ATTEMPTS + 1):
            for _ in range(polls_per_candle):
                await asyncio.sleep(poll_interval)
                info = await get_order_detail(client, current_uuid)
                state = info.get("state")
                executed_vol = float(info.get("executed_volume", 0.0))

                if state == "done" and executed_vol > 0:
                    avg_price = calc_avg_executed_price(info, current_price)
                    raw_buy_krw = avg_price * executed_vol
                    paid_buy_fee = info.get("paid_fee")
                    buy_fee_krw = float(paid_buy_fee) if paid_buy_fee is not None else (raw_buy_krw * FEE_RATE)
                    actual_amount = raw_buy_krw + buy_fee_krw

                    await store.update_task(
                        task_id,
                        {
                            "status": "ACTIVE",
                            "is_active": 1,
                            "buy_order_uuid": current_uuid,
                            "buy_sigma": current_sigma,
                            "buy_price": avg_price,
                            "buy_qty": executed_vol,
                            "buy_amount": actual_amount,
                            "bought_at": datetime.now(timezone.utc).isoformat(),
                            "note": f"매수 체결 완료 (정정 {attempt}회)",
                        },
                    )
                    await store.log_order_event(task_id, market, "bid", current_uuid, current_sigma, avg_price, executed_vol, "DONE")
                    logger.info(
                        f"[매수 체결완료] task_id={task_id} | market={market} | sigma={current_sigma:+.2f}σ | "
                        f"체결가={avg_price:,.0f}원 | 수량={executed_vol:.6f} | 수수료={buy_fee_krw:,.2f}원 | 정정={attempt}회"
                    )
                    msg = (
                        f"✅ <b>[{market}] 매수 체결 완료</b>\n"
                        f"• Task ID: <code>{task_id}</code>\n"
                        f"• 체결 시그마: <b>{current_sigma:+.2f}σ</b> (정정 {attempt}회)\n"
                        f"• 체결가: <b>{avg_price:,.0f}원</b>\n"
                        f"• 체결수량: {executed_vol:.6f} (투입 {actual_amount:,.0f}원, 수수료 {buy_fee_krw:,.1f}원)"
                    )
                    await send_telegram(client, msg, category="fill")
                    return

                if state == "cancel":
                    if executed_vol > 0:
                        avg_price = calc_avg_executed_price(info, current_price)
                        raw_buy_krw = avg_price * executed_vol
                        paid_buy_fee = info.get("paid_fee")
                        buy_fee_krw = float(paid_buy_fee) if paid_buy_fee is not None else (raw_buy_krw * FEE_RATE)
                        actual_amount = raw_buy_krw + buy_fee_krw
                        await store.update_task(
                            task_id,
                            {
                                "status": "ACTIVE",
                                "is_active": 1,
                                "buy_order_uuid": current_uuid,
                                "buy_sigma": current_sigma,
                                "buy_price": avg_price,
                                "buy_qty": executed_vol,
                                "buy_amount": actual_amount,
                                "bought_at": datetime.now(timezone.utc).isoformat(),
                                "note": "부분 체결 후 취소됨 - 체결분 ACTIVE 전환",
                            },
                        )
                        await store.log_order_event(task_id, market, "bid", current_uuid, current_sigma, avg_price, executed_vol, "PARTIAL_DONE")
                    else:
                        await store.update_task(task_id, {"status": "CANCELLED", "is_active": 0, "note": "매수 주문 취소됨"})
                        await store.log_order_event(task_id, market, "bid", current_uuid, current_sigma, current_price, executed_vol, "CANCEL")
                    return

            # 1분 경과 후 미체결 -> 기존 주문 취소 시도
            try:
                await cancel_order(client, current_uuid)
            except Exception as ce:
                latest_info = await get_order_detail(client, current_uuid)
                if latest_info.get("state") == "done" and float(latest_info.get("executed_volume", 0.0)) > 0:
                    continue
                logger.warning(f"[매수 주문 취소 실패/재시도] task_id={task_id} | uuid={current_uuid} | {ce}")

            await asyncio.sleep(0.3)
            after_info = await get_order_detail(client, current_uuid)
            exec_vol = float(after_info.get("executed_volume", 0.0))
            if exec_vol > 0:
                avg_price = calc_avg_executed_price(after_info, current_price)
                raw_buy_krw = avg_price * exec_vol
                paid_buy_fee = after_info.get("paid_fee")
                buy_fee_krw = float(paid_buy_fee) if paid_buy_fee is not None else (raw_buy_krw * FEE_RATE)
                await store.update_task(
                    task_id,
                    {
                        "status": "ACTIVE",
                        "is_active": 1,
                        "buy_order_uuid": current_uuid,
                        "buy_sigma": current_sigma,
                        "buy_price": avg_price,
                        "buy_qty": exec_vol,
                        "buy_amount": raw_buy_krw + buy_fee_krw,
                        "bought_at": datetime.now(timezone.utc).isoformat(),
                        "note": "1분 경과 부분체결 확정 (잔량 취소)",
                    },
                )
                await store.log_order_event(task_id, market, "bid", current_uuid, current_sigma, avg_price, exec_vol, "PARTIAL_DONE")
                return

            await store.log_order_event(task_id, market, "bid", current_uuid, current_sigma, current_price, current_qty, "CANCEL_TIMEOUT_1M")

            if attempt >= MAX_REPRICE_ATTEMPTS:
                await store.update_task(
                    task_id,
                    {"status": "CANCELLED", "is_active": 0, "note": f"최대 정정 횟수({MAX_REPRICE_ATTEMPTS}회) 초과 취소"},
                )
                logger.info(f"[매수 최종 취소] task_id={task_id} | market={market} | 최대 정정 횟수 초과")
                return

            # t+1 시점 최신 캔들로 시그마 재계산
            candles = await fetch_latest_20_candles(client, market)
            latest_price = float(candles[0]["trade_price"])
            closes_20 = np.array([float(c["trade_price"]) for c in reversed(candles[:20])], dtype=float)
            mean = closes_20.mean()
            std = closes_20.std(ddof=0)
            new_sigma = ((latest_price - mean) / std) if std > 0 else 0.0

            # 밴드 내 복귀 시 취소
            if new_sigma > -SIGMA_THRESHOLD:
                await store.update_task(
                    task_id,
                    {
                        "status": "CANCELLED",
                        "is_active": 0,
                        "note": f"t+{attempt + 1} 밴드 복귀(σ={new_sigma:+.2f})로 미체결 취소",
                    },
                )
                logger.info(f"[매수 취소-밴드복귀] task_id={task_id} | market={market} | new_sigma={new_sigma:+.2f}σ")
                return

            # 여전히 하단 이탈(-SIGMA_THRESHOLD 이하) -> 새 -3σ 호가로 정정 주문
            target_sigma = await resolve_target_sigma(market, "buy", new_sigma, {"price": latest_price, "mean": mean, "std": std})
            new_price = round_to_upbit_tick(mean - (target_sigma * std), side="bid")
            if new_price <= 0:
                new_price = round_to_upbit_tick(latest_price, side="bid")
            new_qty = ORDER_AMOUNT_KRW / new_price

            new_order = await place_limit_order(client, market, "bid", new_price, new_qty)
            new_uuid = new_order.get("uuid")

            await store.update_task(
                task_id,
                {
                    "buy_order_uuid": new_uuid,
                    "buy_sigma": new_sigma,
                    "target_buy_price": new_price,
                    "buy_qty": new_qty,
                    "note": f"t+{attempt + 1} 주문 정정 ({current_price:,.0f} -> {new_price:,.0f}원, σ={new_sigma:+.2f})",
                },
            )
            await store.log_order_event(task_id, market, "bid", new_uuid, new_sigma, new_price, new_qty, "REPLACED")
            logger.info(
                f"[매수 주문정정] task_id={task_id} | market={market} | "
                f"{current_price:,.0f}원 -> {new_price:,.0f}원 | new_sigma={new_sigma:+.2f}σ | uuid={new_uuid}"
            )

            current_uuid = new_uuid
            current_sigma = new_sigma
            current_price = new_price
            current_qty = new_qty

    except Exception as e:
        logger.error(f"[매수 감시/정정 오류] task_id={task_id} | {e}")

# ---------------- 매수/매도 주문 집행 ----------------
async def handle_lower_break(client: httpx.AsyncClient, store: TaskStore, market: str, price: float, mean: float, std: float, sigma: float):
    try:
        if await store.has_pending_buy_task(market):
            logger.info(f"[매수 중복 스킵] market={market} | 이미 진행 중인 PENDING_BUY 태스크 존재")
            return

        target_sigma = await resolve_target_sigma(market, "buy", sigma, {"price": price, "mean": mean, "std": std})
        target_price = round_to_upbit_tick(mean - (target_sigma * std), side="bid")
        if target_price <= 0:
            target_price = round_to_upbit_tick(price, side="bid")

        task_id = f"tsk_{market}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        krw_bal = await get_krw_balance(client)
        required_krw = ORDER_AMOUNT_KRW * (1.0 + FEE_RATE)

        if krw_bal < required_krw:
            await store.create_task(
                {
                    "task_id": task_id,
                    "market": market,
                    "status": "INSUFFICIENT_BALANCE",
                    "is_active": 0,
                    "order_sigma": sigma,
                    "buy_sigma": sigma,
                    "target_buy_price": target_price,
                    "buy_amount": ORDER_AMOUNT_KRW,
                    "outcome": "INSUFFICIENT_BALANCE",
                    "note": f"잔액부족 (보유 KRW: {krw_bal:,.0f}원, 필요: {required_krw:,.0f}원)",
                }
            )
            logger.warning(f"[잔액부족] task_id={task_id} | market={market} | sigma={sigma:+.2f}σ | 잔액={krw_bal:,.0f}원")
            msg = (
                f"⚠️ <b>[{market}] 하단 이탈(-{target_sigma:.1f}σ) - 잔액부족</b>\n"
                f"• Task ID: <code>{task_id}</code>\n"
                f"• 주문 시그마: <b>{sigma:+.2f}σ</b>\n"
                f"• 목표 매수가: {target_price:,.0f}원\n"
                f"• 보유 KRW: {krw_bal:,.0f}원 / 필요: {required_krw:,.0f}원"
            )
            await send_telegram(client, msg, category="order")
            return

        qty = ORDER_AMOUNT_KRW / target_price
        order_res = await place_limit_order(client, market, "bid", target_price, qty)
        order_uuid = order_res.get("uuid")

        await store.create_task(
            {
                "task_id": task_id,
                "market": market,
                "status": "PENDING_BUY",
                "is_active": 0,
                "order_sigma": sigma,
                "buy_sigma": sigma,
                "buy_order_uuid": order_uuid,
                "target_buy_price": target_price,
                "buy_qty": qty,
                "buy_amount": ORDER_AMOUNT_KRW,
                "note": "매수 주문 접수 - 1분 단위 체결 감시 및 정정 대기",
            }
        )
        await store.log_order_event(task_id, market, "bid", order_uuid, sigma, target_price, qty, "PLACED")

        logger.info(
            f"[매수 주문] task_id={task_id} | market={market} | order_sigma={sigma:+.2f}σ | "
            f"호가={target_price:,.0f}원 | 수량={qty:.6f} | uuid={order_uuid}"
        )
        msg = (
            f"🚨 <b>[{market}] 하단 이탈 매수 주문</b>\n"
            f"• Task ID: <code>{task_id}</code>\n"
            f"• 주문 시그마: <b>{sigma:+.2f}σ</b> (기준 {target_sigma:.1f}σ)\n"
            f"• 현재가 / 매수호가: {price:,.0f}원 / <b>{target_price:,.0f}원</b>\n"
            f"• 주문금액: {ORDER_AMOUNT_KRW:,.0f}원 | UUID: <code>{order_uuid}</code>"
        )
        await send_telegram(client, msg, category="order")

        asyncio.create_task(
            monitor_and_reprice_buy(client, store, task_id, market, order_uuid, sigma, target_price, qty)
        )
    except Exception as e:
        logger.error(f"[매수 주문 처리 오류] market={market} | sigma={sigma:+.2f}σ | {e}")


async def handle_upper_break(client: httpx.AsyncClient, store: TaskStore, market: str, price: float, mean: float, std: float, sigma: float):
    try:
        target_sigma = await resolve_target_sigma(market, "sell", sigma, {"price": price, "mean": mean, "std": std})
        target_sell_price = round_to_upbit_tick(mean + (target_sigma * std), side="ask")

        target_task = await store.get_lowest_active_buy_task(market)
        if not target_task:
            logger.info(f"[상단 돌파] market={market} | sigma={sigma:+.2f}σ | 매도할 ACTIVE Task 없음")
            msg = (
                f"🔥 <b>[{market}] 상단 돌파(+{target_sigma:.1f}σ)</b>\n"
                f"• 현재가: <b>{price:,.0f}원</b>\n"
                f"• 현재 시그마: <b>{sigma:+.2f}σ</b>\n"
                f"• 활성 매수 Task 없음 (매도 스킵)"
            )
            await send_telegram(client, msg, category="order")
            return

        task_id = target_task["task_id"]
        buy_price = float(target_task["buy_price"])
        sell_qty = float(target_task["buy_qty"])
        sell_price = max(target_sell_price, round_to_upbit_tick(price, side="ask"))

        raw_buy_cost = buy_price * sell_qty
        actual_buy_amount = float(target_task.get("buy_amount") or raw_buy_cost)
        if actual_buy_amount <= raw_buy_cost * 1.0001:
            unit_buy_cost = buy_price * (1.0 + FEE_RATE)
        else:
            unit_buy_cost = actual_buy_amount / sell_qty
        breakeven_price = unit_buy_cost / (1.0 - FEE_RATE)

        if sell_price <= breakeven_price:
            logger.info(
                f"[매도 스킵-손실방지] task_id={task_id} | market={market} | sigma={sigma:+.2f}σ | "
                f"매수가={buy_price:,.0f}원 (손익분기={breakeven_price:,.0f}원) >= 매도예상가={sell_price:,.0f}원"
            )
            msg = (
                f"🛡️ <b>[{market}] 상단 돌파 매도 스킵 (손실 방지)</b>\n"
                f"• Task ID: <code>{task_id}</code>\n"
                f"• 현재 시그마: <b>{sigma:+.2f}σ</b>\n"
                f"• 보유 매수가: <b>{buy_price:,.0f}원</b> (수수료포함 손익분기 {breakeven_price:,.0f}원)\n"
                f"• 매도 예상가(+3σ): <b>{sell_price:,.0f}원</b>\n"
                f"• 사유: 매도 시 손실 발생 구간이므로 <code>ACTIVE</code> 상태 유지"
            )
            await send_telegram(client, msg,category="order")
            return

        order_res = await place_limit_order(client, market, "ask", sell_price, sell_qty)
        order_uuid = order_res.get("uuid")

        await store.update_task(
            task_id,
            {
                "status": "PENDING_SELL",
                "is_active": 1, 
                "sell_order_uuid": order_uuid,
                "sell_sigma": sigma,
                "target_sell_price": sell_price,
                "note": f"매도 주문 접수 (order_sigma={sigma:+.2f}σ)",
            },
        )
        await store.log_order_event(task_id, market, "ask", order_uuid, sigma, sell_price, sell_qty, "PLACED")

        logger.info(
            f"[매도 주문] task_id={task_id} | market={market} | order_sigma={sigma:+.2f}σ | "
            f"매수가={buy_price:,.0f}원 -> 매도호가={sell_price:,.0f}원 | uuid={order_uuid}"
        )
        msg = (
            f"🔥 <b>[{market}] 상단 돌파 매도 주문 (최저 매수가 Task)</b>\n"
            f"• Task ID: <code>{task_id}</code>\n"
            f"• 주문 시그마: <b>{sigma:+.2f}σ</b> (기준 {target_sigma:.1f}σ)\n"
            f"• 매수가 / 매도호가: {buy_price:,.0f}원 → <b>{sell_price:,.0f}원</b>\n"
            f"• 수량: {sell_qty:.6f} | UUID: <code>{order_uuid}</code>"
        )
        await send_telegram(client, msg, category="order")

        asyncio.create_task(
            monitor_and_reprice_sell(client, store, target_task, order_uuid, sigma, sell_price, sell_qty)
        )
    except Exception as e:
        logger.error(f"[매도 주문 처리 오류] market={market} | sigma={sigma:+.2f}σ | {e}")


# ---------------- 메인 실시간 트래킹 루프 ----------------
async def run_sigma_watcher():
    store = TaskStore(DB_FILE, HISTORY_JSON_FILE)

    state = {
        m: {
            "past_19": [],
            "alert_state": "NORMAL",
            "last_alert_time": {"LOWER_BREAK": 0.0, "UPPER_BREAK": 0.0},
            "current_candle_slot": None,
            "alarm_triggered_this_minute": False,
            "latest_snapshot": None,
        }
        for m in MARKETS
    }

    last_logged_minute = None

    async with httpx.AsyncClient() as http_client:
        initial_candles = await asyncio.gather(*(fetch_past_19_closes(http_client, m) for m in MARKETS))
        for m, closes in zip(MARKETS, initial_candles):
            state[m]["past_19"] = closes

        logger.info(
            f"[{', '.join(MARKETS)}] {UNIT}분봉 실주문 엔진 시작 "
            f"(기준: ±{SIGMA_THRESHOLD}σ, 단위: {ORDER_AMOUNT_KRW:,.0f}원, 수수료: {FEE_RATE*100:.2f}%, 정정: {MAX_REPRICE_ATTEMPTS}회)"
        )

        while True:
            try:
                async with websockets.connect(UPBIT_WS_URL, ping_interval=30, ping_timeout=10) as ws:
                    subscribe_msg = [
                        {"ticket": "bb-sigma-trader"},
                        {"type": "ticker", "codes": MARKETS, "isOnlyRealtime": True},
                    ]
                    await ws.send(json.dumps(subscribe_msg))

                    while True:
                        raw = await ws.recv()
                        data = json.loads(raw.decode("utf-8"))
                        market = data.get("code")
                        if market not in state:
                            continue

                        price = float(data["trade_price"])
                        ts_ms = int(data["timestamp"])
                        now_ts = time.time()
                        now_dt = datetime.fromtimestamp(now_ts)

                        if last_logged_minute is None:
                            last_logged_minute = now_dt.minute
                        elif now_dt.minute != last_logged_minute:
                            for m in MARKETS:
                                snap = state[m]["latest_snapshot"]
                                if snap is not None:
                                    logger.info(
                                        f"[{m}] 현재가={snap['price']:,.0f} | "
                                        f"20SMA={snap['mean']:,.0f} | "
                                        f"시그마={snap['sigma']:+.2f}σ | "
                                        f"알람={state[m]['alarm_triggered_this_minute']}"
                                    )
                                state[m]["alarm_triggered_this_minute"] = False
                            last_logged_minute = now_dt.minute

                        m_state = state[market]

                        candle_slot = ts_ms // (UNIT * 60 * 1000)
                        if m_state["current_candle_slot"] is not None and candle_slot != m_state["current_candle_slot"]:
                            m_state["past_19"] = await fetch_past_19_closes(http_client, market)
                            m_state["alert_state"] = "NORMAL"
                        m_state["current_candle_slot"] = candle_slot

                        window = np.array(m_state["past_19"] + [price], dtype=float)
                        mean = window.mean()
                        std = window.std(ddof=0)
                        if std == 0:
                            continue

                        sigma = (price - mean) / std
                        m_state["latest_snapshot"] = {"price": price, "mean": mean, "sigma": sigma}

                        if sigma <= -SIGMA_THRESHOLD:
                            if (
                                m_state["alert_state"] != "LOWER_BREAK"
                                and (now_ts - m_state["last_alert_time"]["LOWER_BREAK"] > COOLDOWN_SEC)
                            ):
                                m_state["alert_state"] = "LOWER_BREAK"
                                m_state["last_alert_time"]["LOWER_BREAK"] = now_ts
                                m_state["alarm_triggered_this_minute"] = True
                                asyncio.create_task(
                                    handle_lower_break(http_client, store, market, price, mean, std, sigma)
                                )

                        elif sigma >= SIGMA_THRESHOLD:
                            if (
                                m_state["alert_state"] != "UPPER_BREAK"
                                and (now_ts - m_state["last_alert_time"]["UPPER_BREAK"] > COOLDOWN_SEC)
                            ):
                                m_state["alert_state"] = "UPPER_BREAK"
                                m_state["last_alert_time"]["UPPER_BREAK"] = now_ts
                                m_state["alarm_triggered_this_minute"] = True
                                asyncio.create_task(
                                    handle_upper_break(http_client, store, market, price, mean, std, sigma)
                                )

                        elif -(SIGMA_THRESHOLD - 0.05) < sigma < (SIGMA_THRESHOLD - 0.05):
                            m_state["alert_state"] = "NORMAL"

            except Exception as e:
                logger.warning(f"[연결 끊김 - 3초 후 재접속] {e}")
                await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(run_sigma_watcher())