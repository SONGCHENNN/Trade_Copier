"""
══════════════════════════════════════════════════════════════
  MT5 SIMPLE TESTER
  1. Tests connection to MT5
  2. Lets you place a trade with your own lot size, SL, TP
  
  SETUP:
    pip install MetaTrader5
    Open MT5, log in, then run: python mt5_simple_test.py
══════════════════════════════════════════════════════════════
"""

import MetaTrader5 as mt5

# ══════════════════════════════════════════════════════════════
# CONFIG — Only change MT5_PATH if needed
# ══════════════════════════════════════════════════════════════
MT5_PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"
SYMBOL = "XAUUSD"
# ══════════════════════════════════════════════════════════════


def main():
    # ── CONNECT ──
    print("\n🔌 Connecting to MT5...")
    if not mt5.initialize(MT5_PATH):
        print(f"❌ Failed: {mt5.last_error()}")
        print("   Make sure MT5 is open and the path is correct.")
        return

    account = mt5.account_info()
    if not account:
        print(f"❌ No account: {mt5.last_error()}")
        mt5.shutdown()
        return

    print(f"✅ Connected!")
    print(f"   Account:  {account.login}")
    print(f"   Balance:  ${account.balance:.2f}")
    print(f"   Equity:   ${account.equity:.2f}")
    print(f"   Leverage: 1:{account.leverage}")
    print(f"   Trading:  {'✅ Allowed' if account.trade_allowed else '❌ Disabled'}")

    # ── SYMBOL CHECK ──
    if not mt5.symbol_select(SYMBOL, True):
        print(f"\n❌ {SYMBOL} not found. Your broker might use a different name.")
        symbols = mt5.symbols_get()
        gold = [s.name for s in symbols if "XAU" in s.name or "GOLD" in s.name.upper()]
        if gold:
            print(f"   Try one of these: {', '.join(gold)}")
        mt5.shutdown()
        return

    tick = mt5.symbol_info_tick(SYMBOL)
    info = mt5.symbol_info(SYMBOL)
    print(f"\n📊 {SYMBOL}")
    print(f"   Bid: {tick.bid}  |  Ask: {tick.ask}  |  Spread: {info.spread} pts")
    print(f"   Min lot: {info.volume_min}  |  Lot step: {info.volume_step}")

    # ── TRADE LOOP ──
    while True:
        print("\n" + "═" * 50)
        print("  PLACE A TRADE")
        print("  Type 'quit' at any time to exit")
        print("═" * 50)

        # Direction
        direction = input("\n  Direction (BUY / SELL): ").strip().upper()
        if direction == "QUIT":
            break
        if direction not in ["BUY", "SELL"]:
            print("  ❌ Must be BUY or SELL")
            continue

        # Lot size
        lot_input = input(f"  Lot size (min {info.volume_min}): ").strip()
        if lot_input.upper() == "QUIT":
            break
        try:
            lots = float(lot_input)
        except ValueError:
            print("  ❌ Enter a number")
            continue

        # SL
        sl_input = input("  Stop Loss price (e.g. 3010.50): ").strip()
        if sl_input.upper() == "QUIT":
            break
        try:
            sl = float(sl_input)
        except ValueError:
            print("  ❌ Enter a number")
            continue

        # TP
        tp_input = input("  Take Profit price (e.g. 3050.00): ").strip()
        if tp_input.upper() == "QUIT":
            break
        try:
            tp = float(tp_input)
        except ValueError:
            print("  ❌ Enter a number")
            continue

        # Refresh price
        tick = mt5.symbol_info_tick(SYMBOL)
        if direction == "BUY":
            price = tick.ask
            order_type = mt5.ORDER_TYPE_BUY
        else:
            price = tick.bid
            order_type = mt5.ORDER_TYPE_SELL

        # Detect filling type
        if info.filling_mode & 2:
            filling = mt5.ORDER_FILLING_FOK
        elif info.filling_mode & 1:
            filling = mt5.ORDER_FILLING_IOC
        else:
            filling = mt5.ORDER_FILLING_RETURN

        # Show summary
        print(f"\n  ┌─────────────────────────────────┐")
        print(f"  │  {direction} {lots} lots {SYMBOL}")
        print(f"  │  Entry:  {price}")
        print(f"  │  SL:     {sl}")
        print(f"  │  TP:     {tp}")
        print(f"  └─────────────────────────────────┘")

        confirm = input("\n  Confirm? (YES / no): ").strip().upper()
        if confirm != "YES":
            print("  Cancelled.")
            continue

        # Send order — auto-try all filling types
        fillings = [
            (mt5.ORDER_FILLING_RETURN, "RETURN"),
            (mt5.ORDER_FILLING_IOC, "IOC"),
            (mt5.ORDER_FILLING_FOK, "FOK"),
        ]

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": SYMBOL,
            "volume": lots,
            "type": order_type,
            "price": price,
            "sl": round(sl, info.digits),
            "tp": round(tp, info.digits),
            "deviation": 30,
            "magic": 999888,
            "comment": "PY_Manual",
            "type_time": mt5.ORDER_TIME_GTC,
        }

        result = None
        for fill_type, fill_name in fillings:
            request["type_filling"] = fill_type
            result = mt5.order_send(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                print(f"  ✅ FILLED! Ticket #{result.order} @ {result.price}")
                print(f"     (Filling type: {fill_name} — remember this for the copier)")
                break
            elif result and result.retcode == 10030:
                print(f"  ⏭️  {fill_name} not supported, trying next...")
                continue
            else:
                # Different error — don't retry
                break

        if result is None:
            print(f"  ❌ Error: {mt5.last_error()}")
        elif result.retcode != mt5.TRADE_RETCODE_DONE:
            print(f"  ❌ Failed! Code: {result.retcode} — {result.comment}")
            errors = {
                10014: "Invalid volume (check lot size / step)",
                10015: "Invalid price",
                10016: "Invalid SL or TP (wrong side or too close)",
                10019: "Not enough money",
                10027: "Enable algo trading in MT5 → Tools → Options",
            }
            if result.retcode in errors:
                print(f"  💡 {errors[result.retcode]}")

    # ── CLEANUP ──
    mt5.shutdown()
    print("\n👋 Disconnected from MT5. Done!")


if __name__ == "__main__":
    main()