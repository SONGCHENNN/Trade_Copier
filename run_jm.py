"""
══════════════════════════════════════════════════════════════
  TELEGRAM -> MT5 SIGNAL COPIER v2.3 — JM_LIVE
  
  Reads signals from Telegram, places 3 trades per signal
  with split TPs and prop firm risk management.
  
  ENTRY LOGIC:
  - Price within 2 pips of signal -> MARKET ORDER (instant)
  - Price needs to retrace to signal -> LIMIT ORDER (auto-cancel after 2 minutes)
  - Price needs to move through signal -> STOP ORDER (auto-cancel after 2 minutes)
  
  LOT SIZING:
  - Based on INITIAL capital (not current equity) for consistent risk
  
  SETUP:
    pip install telethon MetaTrader5
    Fill in CONFIG below -> Open MT5 -> Run script
══════════════════════════════════════════════════════════════
"""

import re
import csv
import os
import sys
import asyncio
import logging
from datetime import datetime
import config

# Fix Windows console encoding (prevents charmap errors)
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# ══════════════════════════════════════════════════════════════
# CONFIG
# ══════════════════════════════════════════════════════════════

# ┌─────────────────────────────────────────────────────────┐
# │  CHANGE THESE 4 LINES WHEN COPYING TO THE OTHER SCRIPT  │
# └─────────────────────────────────────────────────────────┘
ACCOUNT_KEY      = "JM_LIVE"              # was "JM_LIVE"
SESSION_NAME     = "copier_session_jm"        # was "copier_session_jm"
LOG_FILE         = "copier_log_pf.txt"        # was "copier_log_jm.txt"
CSV_FILE         = "trade_journal_pf.csv"     # was "trade_journal_jm.csv"
GROUP_NAME       = "Verity"  
# --- Telegram ---
API_ID = config.API_ID
API_HASH = config.API_HASH
PHONE_NUMBER = config.PHONE_NUMBER

# Signal groups -- list of chat IDs to monitor
SIGNAL_GROUPS = config.SIGNAL_GROUPS[GROUP_NAME]

# --- MT5 ---
MT5_PATH     = config.ACCOUNTS[ACCOUNT_KEY]["path"]
MT5_LOGIN    = config.ACCOUNTS[ACCOUNT_KEY]["login"]
MT5_PASSWORD = config.ACCOUNTS[ACCOUNT_KEY]["password"]
MT5_SERVER   = config.ACCOUNTS[ACCOUNT_KEY]["server"]

# --- Risk Management ---
RISK_PER_SIGNAL = 10.0                 # Total risk % per signal (split across 3 TPs)
MAX_DAILY_LOSS_PCT = 25.0               # Stop trading if daily loss hits this %
MAX_DRAWDOWN_PCT = 25.0                 # Kill bot if account drops this % from start
MAX_SIGNALS_PER_DAY = 80                # Max signals to copy per day
MAX_SPREAD_POINTS = 50                 # Skip if spread exceeds this

# --- Symbols ---
ALLOWED_SYMBOLS = ["XAUUSD"]           # Add more: ["XAUUSD", "BTCUSD"]
SYMBOL_ALIASES = {                     # Map signal names to broker symbols
    "GOLD": "XAUUSD",
    "XAUUSD": "XAUUSD",
}

# ══════════════════════════════════════════════════════════════
# END CONFIG
# ══════════════════════════════════════════════════════════════

# Use a unique logger name per account so basicConfig doesn't collide
log = logging.getLogger(f"Copier_{ACCOUNT_KEY}")
log.setLevel(logging.INFO)
if not log.handlers:
    log.addHandler(logging.FileHandler(LOG_FILE, encoding='utf-8'))
    log.addHandler(logging.StreamHandler(sys.stdout))
for h in log.handlers:
    h.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))


# ══════════════════════════════════════════════════════════════
# TRADE JOURNAL (CSV)
# ══════════════════════════════════════════════════════════════

class TradeJournal:
    HEADERS = [
        "account_label", "timestamp", "signal_time", "symbol", "direction", "signal_entry", 
        "fill_price", "slippage", "sl", "tp", "tp_number", "lots", 
        "order_type", "ticket", "status", "risk_pct", "balance_at_trade", 
        "equity_at_trade", "signals_today", "daily_pl", "comment"
    ]

    def __init__(self, filepath: str):
        self.filepath = filepath
        self._ensure_file()

    def _ensure_file(self):
        if not os.path.exists(self.filepath):
            with open(self.filepath, "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(self.HEADERS)
            log.info(f"Trade journal created: {self.filepath}")

    def log_trade(self, data: dict):
        row = [data.get(h, "") for h in self.HEADERS]
        with open(self.filepath, "a", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(row)

journal = TradeJournal(CSV_FILE)


# ══════════════════════════════════════════════════════════════
# SIGNAL PARSER
# ══════════════════════════════════════════════════════════════

def parse_signal(text: str):
    if not text:
        return None

    text = text.replace("**", "").replace("__", "").replace("``", "")
    emoji_pattern = re.compile(
        "[\U0001F300-\U0001F9FF\U00002702-\U000027B0\U0000FE00-\U0000FE0F"
        "\U0000200D\U00002600-\U000026FF\U0000200B-\U0000200F]+", flags=re.UNICODE
    )
    text = emoji_pattern.sub(" ", text)
    text = re.sub(r' +', ' ', text).strip()
    
    result = {}

    symbol_pattern = r'(XAUUSD|GOLD|BTCUSD|GBPUSD|EURUSD|USDJPY)'
    symbol_match = re.search(symbol_pattern, text.upper())
    title_match = re.search(r'signal\s*[\-\u2013\u2014]+\s*(GOLD|XAUUSD)', text, re.IGNORECASE)
    
    if symbol_match:
        raw_symbol = symbol_match.group(1).upper()
    elif title_match:
        raw_symbol = title_match.group(1).upper()
    else:
        return None
    
    result["symbol"] = SYMBOL_ALIASES.get(raw_symbol, raw_symbol)

    text_upper = text.upper()
    type_match = re.search(r'TRADE\s*TYPE\s*:\s*(BUY|SELL)', text_upper)
    if type_match:
        result["direction"] = type_match.group(1)
    elif "BUY" in text_upper and "SELL" not in text_upper:
        result["direction"] = "BUY"
    elif "SELL" in text_upper and "BUY" not in text_upper:
        result["direction"] = "SELL"
    else:
        return None

    entry_match = re.search(r'ENTRY\s*:?\s*\[?([\d.]+)\]?', text, re.IGNORECASE)
    if entry_match:
        result["entry"] = float(entry_match.group(1))
    else:
        range_match = re.search(r'(?:BUY|SELL)\s*(?:Range)?\s*([\d.]+)\s*[-–]\s*([\d.]+)', text, re.IGNORECASE)
        if range_match:
            result["entry"] = (float(range_match.group(1)) + float(range_match.group(2))) / 2
            result["entry_min"] = float(range_match.group(1))
            result["entry_max"] = float(range_match.group(2))
        else:
            return None

    tp1_match = re.search(r'TP\s*1\s*:?\s*([\d.]+)', text, re.IGNORECASE)
    tp2_match = re.search(r'TP\s*2\s*:?\s*([\d.]+)', text, re.IGNORECASE)
    tp3_match = re.search(r'TP\s*3\s*:?\s*([\d.]+)', text, re.IGNORECASE)
    
    result["tps"] = []
    if tp1_match: result["tps"].append(float(tp1_match.group(1)))
    if tp2_match: result["tps"].append(float(tp2_match.group(1)))
    if tp3_match: result["tps"].append(float(tp3_match.group(1)))
    
    if not result["tps"]:
        tp_match = re.search(r'TP\s*:?\s*([\d.]+)', text, re.IGNORECASE)
        if tp_match:
            result["tps"] = [float(tp_match.group(1))]
    
    if not result["tps"]:
        return None

    sl_match = re.search(r'STOP\s*LOSS\s*:?\s*\[?([\d.]+)\]?', text, re.IGNORECASE)
    if not sl_match:
        sl_match = re.search(r'SL\s*:?\s*\[?([\d.]+)\]?', text, re.IGNORECASE)
    
    if sl_match:
        result["sl"] = float(sl_match.group(1))
    else:
        return None

    # Validate
    entry = result["entry"]
    sl = result["sl"]
    tp1 = result["tps"][0]
    
    if result["direction"] == "BUY":
        if sl >= entry: return None
        if tp1 <= entry: return None
    else:
        if sl <= entry: return None
        if tp1 >= entry: return None

    return result


# ══════════════════════════════════════════════════════════════
# MT5 EXECUTOR
# ══════════════════════════════════════════════════════════════

class MT5Executor:
    def __init__(self, account_label="UNKNOWN"):
        self.account_label = account_label
        self.signals_today = 0
        self.last_trade_date = None
        self.initial_balance = 0
        self.initialized = False
        self.mt5 = None
        self.dd_breached = False
        self.active_groups = []
        # Track pending limit orders for auto-cancel after timeout
        # Each entry: {"tickets": [order_tickets], "created": datetime, "signal": signal_dict}
        self.pending_limits = []

    def connect(self) -> bool:
        try:
            import MetaTrader5 as mt5
            self.mt5 = mt5
        except ImportError:
            log.error("MetaTrader5 not installed! pip install MetaTrader5")
            return False

        if not mt5.initialize(MT5_PATH):
            log.error(f"MT5 init failed: {mt5.last_error()}")
            return False

        if MT5_LOGIN > 0 and MT5_PASSWORD and MT5_SERVER:
            if not mt5.login(MT5_LOGIN, password=MT5_PASSWORD, server=MT5_SERVER):
                log.error(f"MT5 login failed: {mt5.last_error()}")
                return False

        account = mt5.account_info()
        if not account:
            log.error("Failed to get account info")
            return False

        self.initial_balance = 500.00  # account.balance
        self.initialized = True

        log.info(f"MT5 Connected | Account: {account.login} | "
                 f"Balance: ${account.balance:.2f} | Server: {account.server}")
        return True

    def disconnect(self):
        if self.initialized:
            self.mt5.shutdown()
            self.initialized = False

    def _reset_daily(self):
        today = datetime.now().date()
        if self.last_trade_date != today:
            self.signals_today = 0
            self.last_trade_date = today

    def _check_daily_loss(self) -> bool:
        mt5 = self.mt5
        balance = mt5.account_info().balance
        max_loss = balance * (MAX_DAILY_LOSS_PCT / 100.0)

        start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        history = mt5.history_deals_get(start, datetime.now())
        daily_pl = 0
        if history:
            for deal in history:
                if deal.magic == 999888:
                    daily_pl += deal.profit + deal.swap + deal.commission

        positions = mt5.positions_get()
        floating = 0
        if positions:
            for p in positions:
                if p.magic == 999888:
                    floating += p.profit + p.swap + p.commission

        total = daily_pl + floating
        if total <= -max_loss:
            log.warning(f"DAILY LOSS LIMIT! P&L: ${total:.2f} | Limit: -${max_loss:.2f}")
            return True
        return False

    def _check_max_drawdown(self) -> bool:
        equity = self.mt5.account_info().equity
        min_equity = self.initial_balance * (1.0 - MAX_DRAWDOWN_PCT / 100.0)
        if equity <= min_equity:
            log.warning(f"MAX DRAWDOWN! Equity: ${equity:.2f} | Limit: ${min_equity:.2f}")
            self.dd_breached = True
            return True
        return False

    def _calc_lots(self, symbol: str, sl_distance: float, risk_pct: float) -> float:
        mt5 = self.mt5
        account = mt5.account_info()
        info = mt5.symbol_info(symbol)

        if not account or not info or sl_distance <= 0:
            return info.volume_min if info else 0.01

        # Use INITIAL balance (not current equity) for consistent lot sizing
        # This prevents "win small / lose big" drift as equity fluctuates
        risk_money = self.initial_balance * risk_pct / 100.0

        tick_value = info.trade_tick_value
        tick_size = info.trade_tick_size

        if tick_size == 0 or tick_value == 0:
            return info.volume_min

        loss_per_lot = (sl_distance / tick_size) * tick_value
        if loss_per_lot == 0:
            return info.volume_min

        lots = risk_money / loss_per_lot
        step = info.volume_step
        lots = max(int(lots / step) * step, info.volume_min)
        lots = min(lots, info.volume_max)
        return round(lots, 2)

    def execute_signal(self, signal: dict) -> bool:
        if not self.initialized:
            log.error("MT5 not initialized")
            return False

        if self.dd_breached:
            log.error("Max drawdown breached -- bot disabled")
            return False

        self._reset_daily()
        mt5 = self.mt5

        symbol = signal["symbol"]
        direction = signal["direction"]
        entry = signal["entry"]
        sl = signal["sl"]
        tps = signal["tps"]

        def _log_skip(reason):
            journal.log_trade({
                "account_label": self.account_label,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "signal_time": datetime.now().strftime("%H:%M:%S"),
                "symbol": symbol,
                "direction": direction,
                "signal_entry": entry,
                "sl": sl,
                "tp": tps[0] if tps else "",
                "status": "SKIPPED",
                "signals_today": self.signals_today,
                "comment": reason,
            })

        if self._check_max_drawdown():
            _log_skip("Max drawdown breached")
            return False
        if self._check_daily_loss():
            _log_skip("Daily loss limit hit")
            return False
        if MAX_SIGNALS_PER_DAY > 0 and self.signals_today >= MAX_SIGNALS_PER_DAY:
            log.warning(f"Signal limit reached ({MAX_SIGNALS_PER_DAY}/day)")
            _log_skip(f"Signal limit {MAX_SIGNALS_PER_DAY}/day")
            return False

        if symbol not in ALLOWED_SYMBOLS:
            log.info(f"{symbol} not in allowed list")
            _log_skip(f"Symbol {symbol} not allowed")
            return False

        if not mt5.symbol_select(symbol, True):
            log.error(f"Can't select {symbol}")
            return False

        tick = mt5.symbol_info_tick(symbol)
        info = mt5.symbol_info(symbol)
        if not tick or not info:
            log.error(f"Can't get tick/info for {symbol}")
            return False

        if info.spread > MAX_SPREAD_POINTS:
            log.warning(f"Spread too wide: {info.spread}pts (max {MAX_SPREAD_POINTS})")
            _log_skip(f"Spread {info.spread}pts > {MAX_SPREAD_POINTS}")
            return False

        point = info.point
        digits = info.digits

        # ── Determine entry method: MARKET / LIMIT / STOP ──
        # Market: price is within 2 pips of signal entry
        # Limit:  price needs to retrace TO the entry (e.g. BUY and price is above entry)
        # Stop:   price needs to move THROUGH the entry (e.g. BUY and price is below entry)
        if direction == "BUY":
            current = tick.ask
            diff = current - entry  # positive = price above entry, negative = below
            if abs(diff) <= 50 * point:
                order_mode = "MARKET"
            elif diff > 0:
                order_mode = "LIMIT"   # Price above entry -> BUY LIMIT (wait for drop)
            else:
                order_mode = "STOP"    # Price below entry -> BUY STOP (wait for rise)
        else:
            current = tick.bid
            diff = entry - current  # positive = price below entry, negative = above
            if abs(diff) <= 50 * point:
                order_mode = "MARKET"
            elif diff > 0:
                order_mode = "LIMIT"   # Price below entry -> SELL LIMIT (wait for rise)
            else:
                order_mode = "STOP"    # Price above entry -> SELL STOP (wait for drop)

        num_trades = len(tps)
        risk_per_trade = RISK_PER_SIGNAL / num_trades
        sl_distance = abs(entry - sl)

        if order_mode == "MARKET":
            log.info(f"SIGNAL: {direction} {symbol} @ {entry} | MARKET ORDER | "
                     f"SL: {sl} | TPs: {tps} | Risk/trade: {risk_per_trade:.3f}%")
        elif order_mode == "LIMIT":
            log.info(f"SIGNAL: {direction} {symbol} @ {entry} | LIMIT ORDER (2min expiry) | "
                     f"Current: {current} | SL: {sl} | TPs: {tps}")
        else:
            log.info(f"SIGNAL: {direction} {symbol} @ {entry} | STOP ORDER (2min expiry) | "
                     f"Current: {current} | SL: {sl} | TPs: {tps}")

        trades_placed = 0
        account_now = mt5.account_info()
        group_tickets = []
        group_tps = []
        limit_tickets = []  # Track limit order tickets for auto-cancel

        for i, tp in enumerate(tps):
            lots = self._calc_lots(symbol, sl_distance, risk_per_trade)

            if order_mode == "MARKET":
                # Market order -- price is within range
                price = tick.ask if direction == "BUY" else tick.bid
                action = mt5.TRADE_ACTION_DEAL
                order_type = mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL
                label = f"TP{i+1}_MKT"
                order_type_str = "MARKET"
            elif order_mode == "LIMIT":
                # Limit order -- price needs to retrace to entry
                price = round(entry, digits)
                action = mt5.TRADE_ACTION_PENDING
                if direction == "BUY":
                    order_type = mt5.ORDER_TYPE_BUY_LIMIT   # Price above -> wait for drop
                else:
                    order_type = mt5.ORDER_TYPE_SELL_LIMIT   # Price below -> wait for rise
                label = f"TP{i+1}_LMT"
                order_type_str = "LIMIT"
            else:
                # Stop order -- price needs to move through entry
                price = round(entry, digits)
                action = mt5.TRADE_ACTION_PENDING
                if direction == "BUY":
                    order_type = mt5.ORDER_TYPE_BUY_STOP    # Price below -> wait for rise
                else:
                    order_type = mt5.ORDER_TYPE_SELL_STOP    # Price above -> wait for drop
                label = f"TP{i+1}_STP"
                order_type_str = "STOP"

            request = {
                "action": action,
                "symbol": symbol,
                "volume": lots,
                "type": order_type,
                "price": round(price, digits),
                "sl": round(sl, digits),
                "tp": round(tp, digits),
                "deviation": 30,
                "magic": 999888,
                "comment": f"TG_{label}",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": mt5.ORDER_FILLING_FOK,
            }

            result = mt5.order_send(request)

            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                trades_placed += 1

                if order_mode == "MARKET":
                    fill_price = result.price
                    slippage = round(abs(fill_price - entry), digits)
                    group_tickets.append(result.order)
                    group_tps.append(tp)

                    log.info(f"  [OK] Trade {i+1}/{num_trades} | {label} | "
                             f"Ticket #{result.order} @ {fill_price} | "
                             f"{lots} lots | SL:{sl} TP:{tp} | Slip:{slippage}")

                    journal.log_trade({
                        "account_label": self.account_label,
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "signal_time": datetime.now().strftime("%H:%M:%S"),
                        "symbol": symbol,
                        "direction": direction,
                        "signal_entry": entry,
                        "fill_price": fill_price,
                        "slippage": slippage,
                        "sl": sl,
                        "tp": tp,
                        "tp_number": f"TP{i+1}",
                        "lots": lots,
                        "order_type": order_type_str,
                        "ticket": result.order,
                        "status": "FILLED",
                        "risk_pct": round(risk_per_trade, 4),
                        "balance_at_trade": round(account_now.balance, 2),
                        "equity_at_trade": round(account_now.equity, 2),
                        "signals_today": self.signals_today + 1,
                        "comment": label,
                    })
                else:
                    # Pending order (limit or stop) placed -- track for auto-cancel
                    limit_tickets.append(result.order)

                    log.info(f"  [{order_type_str}] Trade {i+1}/{num_trades} | {label} | "
                             f"Order #{result.order} @ {price} | "
                             f"{lots} lots | SL:{sl} TP:{tp} | Expires in 2min")

                    journal.log_trade({
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "signal_time": datetime.now().strftime("%H:%M:%S"),
                        "symbol": symbol,
                        "direction": direction,
                        "signal_entry": entry,
                        "fill_price": "",
                        "slippage": "",
                        "sl": sl,
                        "tp": tp,
                        "tp_number": f"TP{i+1}",
                        "lots": lots,
                        "order_type": order_type_str,
                        "ticket": result.order,
                        "status": f"{order_type_str}_PLACED",
                        "risk_pct": round(risk_per_trade, 4),
                        "balance_at_trade": round(account_now.balance, 2),
                        "equity_at_trade": round(account_now.equity, 2),
                        "signals_today": self.signals_today + 1,
                        "comment": f"{label} - 2min expiry",
                    })
            else:
                error_msg = result.comment if result else str(mt5.last_error())
                error_code = result.retcode if result else 0
                log.error(f"  [FAIL] Trade {i+1}/{num_trades} failed | "
                         f"Code: {error_code} -- {error_msg}")

                journal.log_trade({
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "signal_time": datetime.now().strftime("%H:%M:%S"),
                    "symbol": symbol,
                    "direction": direction,
                    "signal_entry": entry,
                    "sl": sl,
                    "tp": tp,
                    "tp_number": f"TP{i+1}",
                    "lots": lots,
                    "order_type": order_type_str,
                    "status": f"FAILED_{error_code}",
                    "risk_pct": round(risk_per_trade, 4),
                    "balance_at_trade": round(account_now.balance, 2),
                    "equity_at_trade": round(account_now.equity, 2),
                    "signals_today": self.signals_today,
                    "comment": error_msg,
                })

                if trades_placed == 0:
                    log.error("  First trade failed -- skipping remaining TPs")
                    return False

        if trades_placed > 0:
            self.signals_today += 1
            log.info(f"  Signal complete: {trades_placed}/{num_trades} trades placed | "
                     f"Signals today: {self.signals_today}/{MAX_SIGNALS_PER_DAY}")

            # Register market fills for SL management
            if len(group_tickets) > 1:
                self.active_groups.append({
                    "tickets": group_tickets,
                    "tps": group_tps,
                    "entry": entry,
                    "direction": direction,
                    "symbol": symbol,
                    "sl_moved": [False] * len(group_tickets), 
                })
                log.info(f"  Registered signal group: {len(group_tickets)} trades for SL management")

            # Register limit orders for 2-minute auto-cancel
            if limit_tickets:
                self.pending_limits.append({
                    "tickets": limit_tickets,
                    "created": datetime.now(),
                    "entry": entry,
                    "direction": direction,
                    "symbol": symbol,
                    "tps": [tps[i] for i in range(len(limit_tickets))],
                    "order_type_str": order_type_str,  # "LIMIT" or "STOP"
                })
                log.info(f"  Registered {len(limit_tickets)} {order_type_str.lower()} orders -- auto-cancel in 2 minutes")

            return True
        return False

    def monitor_positions(self):
        if not self.initialized or not self.active_groups:
            return

        mt5 = self.mt5
        groups_to_remove = []

        for g_idx, group in enumerate(self.active_groups):
            tickets = group["tickets"]
            tps = group["tps"]
            direction = group["direction"]
            symbol = group["symbol"]
            sl_moved = group["sl_moved"]

            info = mt5.symbol_info(symbol)
            if not info:
                continue
            digits = info.digits

            still_open = []
            closed_indices = []

            for i, ticket in enumerate(tickets):
                position = mt5.positions_get(ticket=ticket)
                if position and len(position) > 0:
                    still_open.append(i)
                else:
                    closed_indices.append(i)

            if len(still_open) == 0:
                groups_to_remove.append(g_idx)
                continue

            for closed_idx in closed_indices:
                if sl_moved[closed_idx]:
                    continue

                sl_moved[closed_idx] = True
                # Any TP hit -> move SL to entry (breakeven)
                new_sl = round(group["entry"], digits)

                for open_idx in still_open:
                    if open_idx <= closed_idx:
                        continue 

                    open_ticket = tickets[open_idx]
                    pos = mt5.positions_get(ticket=open_ticket)
                    if not pos or len(pos) == 0:
                        continue

                    current_sl = pos[0].sl
                    current_tp = pos[0].tp

                    should_move = False
                    if direction == "BUY" and new_sl > current_sl:
                        should_move = True
                    elif direction == "SELL" and (new_sl < current_sl or current_sl == 0):
                        should_move = True

                    if should_move:
                        request = {
                            "action": mt5.TRADE_ACTION_SLTP,
                            "symbol": symbol,
                            "position": open_ticket,
                            "sl": new_sl,
                            "tp": current_tp,
                        }
                        result = mt5.order_send(request)

                        if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                            log.info(f"  [LOCK] SL MOVED | Ticket #{open_ticket} | "
                                     f"TP{closed_idx+1} hit -> SL moved to BREAKEVEN ({new_sl}) | "
                                     f"Locking TP{open_idx+1}")

                            journal.log_trade({
                                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "symbol": symbol,
                                "direction": direction,
                                "signal_entry": group["entry"],
                                "sl": new_sl,
                                "tp": current_tp,
                                "tp_number": f"TP{open_idx+1}",
                                "order_type": "SL_MODIFY",
                                "ticket": open_ticket,
                                "status": "SL_MOVED",
                                "signals_today": self.signals_today,
                                "comment": f"TP{closed_idx+1} hit -> SL to BE ({new_sl})",
                            })
                        else:
                            err = result.comment if result else str(mt5.last_error())
                            log.error(f"  [FAIL] SL modify failed for #{open_ticket}: {err}")

        for idx in sorted(groups_to_remove, reverse=True):
            self.active_groups.pop(idx)

    def monitor_pending_limits(self):
        """
        Cancel unfilled pending orders (limit or stop) after 2 minutes.
        If an order filled before the timeout, register it for SL management.
        """
        if not self.initialized or not self.pending_limits:
            return

        mt5 = self.mt5
        now = datetime.now()
        groups_to_remove = []

        for g_idx, group in enumerate(self.pending_limits):
            tickets = group["tickets"]
            created = group["created"]
            elapsed = (now - created).total_seconds()
            otype = group.get("order_type_str", "LIMIT")  # backwards compat

            still_pending = []
            filled_tickets = []
            filled_tps = []

            for i, ticket in enumerate(tickets):
                # Check if order is still pending
                order = mt5.orders_get(ticket=ticket)
                if order and len(order) > 0:
                    # Order still pending
                    still_pending.append((i, ticket))
                else:
                    # Order no longer pending -- check if it filled (became a position)
                    position = mt5.positions_get(ticket=ticket)
                    if position and len(position) > 0:
                        filled_tickets.append(ticket)
                        if i < len(group["tps"]):
                            filled_tps.append(group["tps"][i])
                        log.info(f"  [OK] {otype} order #{ticket} FILLED")

                        journal.log_trade({
                            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
                            "symbol": group["symbol"],
                            "direction": group["direction"],
                            "signal_entry": group["entry"],
                            "fill_price": position[0].price_open,
                            "ticket": ticket,
                            "status": f"{otype}_FILLED",
                            "comment": f"Filled after {elapsed:.0f}s",
                        })

            # Register any filled limits for SL management
            if len(filled_tickets) > 1:
                self.active_groups.append({
                    "tickets": filled_tickets,
                    "tps": filled_tps,
                    "entry": group["entry"],
                    "direction": group["direction"],
                    "symbol": group["symbol"],
                    "sl_moved": [False] * len(filled_tickets),
                })

            # Cancel remaining pending orders after 2 minutes
            if elapsed >= 120:
                for i, ticket in still_pending:
                    cancel_request = {
                        "action": mt5.TRADE_ACTION_REMOVE,
                        "order": ticket,
                    }
                    result = mt5.order_send(cancel_request)
                    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                        log.info(f"  [CANCEL] {otype} order #{ticket} cancelled after 2 minutes")

                        journal.log_trade({
                            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
                            "symbol": group["symbol"],
                            "direction": group["direction"],
                            "signal_entry": group["entry"],
                            "ticket": ticket,
                            "status": f"{otype}_CANCELLED",
                            "comment": "2min timeout",
                        })
                    else:
                        err = result.comment if result else str(mt5.last_error())
                        log.error(f"  [FAIL] Cancel failed for #{ticket}: {err}")

                groups_to_remove.append(g_idx)

            # Also remove if all orders resolved (filled or cancelled)
            elif len(still_pending) == 0:
                groups_to_remove.append(g_idx)

        for idx in sorted(groups_to_remove, reverse=True):
            self.pending_limits.pop(idx)


# ══════════════════════════════════════════════════════════════
# TELEGRAM LISTENER
# ══════════════════════════════════════════════════════════════

async def run_copier():
    try:
        from telethon import TelegramClient, events
    except ImportError:
        log.error("Telethon not installed! pip install telethon")
        return

    # ── Connect MT5 ──
    executor = MT5Executor(account_label=ACCOUNT_KEY)
    if not executor.connect():
        log.error("MT5 connection failed. Is MT5 open?")
        return

    # ── Connect Telegram ──
    client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
    await client.start(phone=PHONE_NUMBER)
    log.info("Telegram connected!")

    # ── Resolve signal groups ──
    group_names = []
    for gid in SIGNAL_GROUPS:
        try:
            entity = await client.get_entity(gid)
            name = entity.title if hasattr(entity, 'title') else str(gid)
            group_names.append(name)
            log.info(f"Monitoring: {name} (ID: {gid})")
        except Exception as e:
            log.error(f"Can't find group {gid}: {e}")

    if not group_names:
        log.error("No valid groups found! Listing your groups:")
        async for dialog in client.iter_dialogs():
            if dialog.is_group or dialog.is_channel:
                log.info(f"  {dialog.name} | ID: {dialog.id}")
        executor.disconnect()
        return

    # ── Message handler ──
    @client.on(events.NewMessage(chats=SIGNAL_GROUPS))
    async def handle(event):
        text = event.message.text
        if not text:
            return

        # Sanitize text for safe logging (strip emojis and markdown before printing)
        safe_text = text.replace("**", "").replace("__", "")
        safe_text = re.sub(r'[^\x00-\x7F]+', '', safe_text)  # Remove non-ASCII
        safe_text = safe_text.strip()[:100]
        log.info(f"New message: {safe_text}...")

        signal = parse_signal(text)
        if not signal:
            log.info("Not a valid signal -- ignored")
            return

        log.info(f"SIGNAL PARSED: {signal['direction']} {signal['symbol']} "
                 f"@ {signal['entry']} | SL: {signal['sl']} | TPs: {signal['tps']}")

        executor.execute_signal(signal)

    # ── Running ──
    account = executor.mt5.account_info()
    log.info("-------------------------------------------")
    log.info(f"  TELEGRAM -> MT5 COPIER RUNNING [{ACCOUNT_KEY}]")
    log.info("  ** MARKET / LIMIT / STOP EXECUTION **")
    log.info(f"  Lot sizing:     Based on INITIAL balance (${executor.initial_balance:.2f})")
    log.info(f"  Groups:         {', '.join(group_names)}")
    log.info(f"  Account:        {account.login}")
    log.info(f"  Balance:        ${account.balance:.2f}")
    log.info(f"  Risk/signal:    {RISK_PER_SIGNAL}% (split across TPs)")
    log.info(f"  Daily loss cap: {MAX_DAILY_LOSS_PCT}%")
    log.info(f"  Max drawdown:   {MAX_DRAWDOWN_PCT}%")
    log.info(f"  Max signals/day:{MAX_SIGNALS_PER_DAY}")
    log.info(f"  Symbols:        {ALLOWED_SYMBOLS}")
    log.info(f"  SL Management:  TP hit -> move SL to BREAKEVEN")
    log.info("  Press Ctrl+C to stop")
    log.info("-------------------------------------------")

    # ── Background position monitor ──
    async def position_monitor():
        """Check every 5 seconds for TP hits (SL management) and limit order timeouts."""
        while True:
            try:
                executor.monitor_positions()
                executor.monitor_pending_limits()
            except Exception as e:
                log.error(f"Monitor error: {e}")
            await asyncio.sleep(5)

    # Start background monitor
    monitor_task = asyncio.create_task(position_monitor())

    try:
        await client.run_until_disconnected()
    except KeyboardInterrupt:
        log.info("Stopping...")
    finally:
        monitor_task.cancel()
        executor.disconnect()
        log.info("Done.")


# ══════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("-------------------------------------------")
    print(f"  TELEGRAM -> MT5 COPIER [{ACCOUNT_KEY}]")
    print("-------------------------------------------")

    errors = []
    if API_ID == 123456:
        errors.append("API_ID not set")
    if API_HASH == "your_api_hash_here":
        errors.append("API_HASH not set")
    if not SIGNAL_GROUPS:
        errors.append("SIGNAL_GROUPS not set")

    if errors:
        print("\n!! CONFIG NEEDED:")
        for e in errors:
            print(f"  - {e}")
        print("\nFill in the CONFIG section at the top of this file.")
    else:
        asyncio.run(run_copier())