"""
══════════════════════════════════════════════════════════════
  TELEGRAM -> MT5 SIGNAL COPIER v3.0
  
  Two-case signal handling for XAUUSD:
  
  CASE 1 (Instant Signal - two messages):
    1. Short msg arrives: "Gold sell 4348" / "GOLD BUY NOW"
    2. Bot enters 9 trades IMMEDIATELY at market (default 15pt SL)
    3. Detail msg arrives with TPs/SL -> update all positions
  
  CASE 2 (Range Signal - single message):
    1. Full msg: "XAUUSD BUY 4658/4653 TP1 4661 ... SL 4642"
    2. Price within range -> 9 market orders
    3. Price outside range -> 9 pending orders at midpoint (2min expiry)
  
  LOT SIZING:
    - 1% total risk per signal, always divided by 9
    - Based on INITIAL capital (not current equity)
  
  SETUP:
    pip install telethon MetaTrader5
    Fill in config.py -> Open MT5 -> Run script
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

ACCOUNT_KEY      = "PROP_FIRM_2"
SESSION_NAME     = "copier_session_pf_joan"
LOG_FILE         = "copier_log_pf.txt"
CSV_FILE         = "trade_journal_pf.csv"
GROUP_NAME       = "Joan"

# --- Telegram ---
API_ID       = config.API_ID
API_HASH     = config.API_HASH
PHONE_NUMBER = config.PHONE_NUMBER
SIGNAL_GROUPS = config.SIGNAL_GROUPS[GROUP_NAME]

# --- MT5 ---
MT5_PATH     = config.ACCOUNTS[ACCOUNT_KEY]["path"]
MT5_LOGIN    = config.ACCOUNTS[ACCOUNT_KEY]["login"]
MT5_PASSWORD = config.ACCOUNTS[ACCOUNT_KEY]["password"]
MT5_SERVER   = config.ACCOUNTS[ACCOUNT_KEY]["server"]

# --- Risk Management ---
RISK_PER_SIGNAL    = 1.0       # Total risk % per signal (split across 9 trades)
NUM_TRADES         = 9         # Always 9 trades per signal
DEFAULT_SL_POINTS  = 15.0      # Default SL distance for Case 1 instant entry
DETAIL_TIMEOUT_SEC = 60        # Seconds to wait for detail msg after instant signal
PENDING_ORDER_EXPIRY = 120     # Seconds before pending orders auto-cancel

MAX_DAILY_LOSS_PCT   = 3.0
MAX_DRAWDOWN_PCT     = 6.0
MAX_SIGNALS_PER_DAY  = 80
MAX_SPREAD_POINTS    = 50

# --- Symbols ---
ALLOWED_SYMBOLS = ["XAUUSD"]
SYMBOL_ALIASES  = {
    "GOLD": "XAUUSD",
    "XAUUSD": "XAUUSD",
}

# ══════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════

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
        "account_label", "timestamp", "signal_time", "symbol", "direction",
        "signal_entry", "fill_price", "slippage", "sl", "tp", "tp_number",
        "lots", "order_type", "ticket", "status", "risk_pct",
        "balance_at_trade", "equity_at_trade", "signals_today", "daily_pl",
        "comment"
    ]

    def __init__(self, filepath: str):
        self.filepath = filepath
        self._ensure_file()

    def _ensure_file(self):
        if not os.path.exists(self.filepath):
            with open(self.filepath, "w", newline="") as f:
                csv.writer(f).writerow(self.HEADERS)
            log.info(f"Trade journal created: {self.filepath}")

    def log_trade(self, data: dict):
        row = [data.get(h, "") for h in self.HEADERS]
        with open(self.filepath, "a", newline="") as f:
            csv.writer(f).writerow(row)

journal = TradeJournal(CSV_FILE)


# ══════════════════════════════════════════════════════════════
# SIGNAL PARSER
# ══════════════════════════════════════════════════════════════

# Superscript digit mapping
SUPERSCRIPT_MAP = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹', '0123456789')

def _clean_text(text: str) -> str:
    """Strip emojis, markdown, normalize superscripts, collapse whitespace."""
    text = text.replace("**", "").replace("__", "").replace("``", "")
    # Remove emojis
    emoji_pattern = re.compile(
        "[\U0001F300-\U0001F9FF\U00002702-\U000027B0\U0000FE00-\U0000FE0F"
        "\U0000200D\U00002600-\U000026FF\U0000200B-\U0000200F]+",
        flags=re.UNICODE
    )
    text = emoji_pattern.sub(" ", text)
    # Normalize superscript digits -> regular digits
    text = text.translate(SUPERSCRIPT_MAP)
    text = re.sub(r' +', ' ', text).strip()
    return text


def parse_detail_signal(text: str) -> dict | None:
    """
    Parse a FULL detail signal with entry range, TPs, and SL.
    
    Matches messages like:
      XAUUSD SELL 4360/4364
      TP1  4357
      TP2  4354
      ...
      SL   4770
    
    Returns dict with: symbol, direction, entry_high, entry_low, entry (midpoint),
                       tps (list), sl
    Returns None if not a valid detail signal.
    """
    cleaned = _clean_text(text)
    upper = cleaned.upper()

    # ── Symbol ──
    sym_match = re.search(r'(XAUUSD|GOLD)', upper)
    if not sym_match:
        return None
    symbol = SYMBOL_ALIASES.get(sym_match.group(1), sym_match.group(1))

    # ── Direction ──
    if "BUY" in upper and "SELL" not in upper:
        direction = "BUY"
    elif "SELL" in upper and "BUY" not in upper:
        direction = "SELL"
    else:
        return None

    # ── Entry range (slash-separated): "4360/4364" ──
    range_match = re.search(
        r'(?:BUY|SELL)\s+(?:NOW\s+)?(\d+\.?\d*)\s*/\s*(\d+\.?\d*)',
        upper
    )
    if not range_match:
        return None

    price_a = float(range_match.group(1))
    price_b = float(range_match.group(2))
    entry_low  = min(price_a, price_b)
    entry_high = max(price_a, price_b)
    entry_mid  = (price_a + price_b) / 2.0

    # ── TPs (TP1 through TP9) ──
    tp_matches = re.findall(r'TP\s*(\d+)\s+([\d.]+)', cleaned, re.IGNORECASE)
    if not tp_matches:
        return None

    # Sort by TP number and extract prices
    tp_matches.sort(key=lambda x: int(x[0]))
    tps = [float(price) for _, price in tp_matches]

    if len(tps) == 0:
        return None

    # ── SL ──
    sl_match = re.search(r'SL\s+([\d.]+)', cleaned, re.IGNORECASE)
    if not sl_match:
        return None
    sl = float(sl_match.group(1))

    # ── Validate direction vs prices ──
    tp1 = tps[0]
    if direction == "BUY":
        if sl >= entry_mid:
            return None
        if tp1 <= entry_mid:
            return None
    else:
        if sl <= entry_mid:
            return None
        if tp1 >= entry_mid:
            return None

    return {
        "type":       "DETAIL",
        "symbol":     symbol,
        "direction":  direction,
        "entry":      entry_mid,
        "entry_low":  entry_low,
        "entry_high": entry_high,
        "tps":        tps,
        "sl":         sl,
    }


def parse_instant_signal(text: str) -> dict | None:
    """
    Parse a SHORT instant signal (no TPs, no SL).
    
    Matches messages like:
      "Gold sell 4348"
      "GOLD BUY NOW 4658"
      "GOLD SELL NOW"
    
    Returns dict with: symbol, direction, mentioned_price (optional)
    Returns None if not a valid instant signal.
    """
    cleaned = _clean_text(text)
    upper = cleaned.upper()

    # Reject if this looks like a detail message (has TPs or SL)
    if re.search(r'TP\s*\d', upper) or re.search(r'SL\s+\d', upper):
        return None

    # ── Symbol ──
    sym_match = re.search(r'(XAUUSD|GOLD)', upper)
    if not sym_match:
        return None
    symbol = SYMBOL_ALIASES.get(sym_match.group(1), sym_match.group(1))

    # ── Direction ──
    if "BUY" in upper and "SELL" not in upper:
        direction = "BUY"
    elif "SELL" in upper and "BUY" not in upper:
        direction = "SELL"
    else:
        return None

    # ── Optional price ──
    # Pattern: "GOLD SELL 4348" or "GOLD BUY NOW 4658"
    price_match = re.search(
        r'(?:BUY|SELL)\s+(?:NOW\s+)?(\d{4,5}\.?\d*)',
        upper
    )
    mentioned_price = float(price_match.group(1)) if price_match else None

    return {
        "type":            "INSTANT",
        "symbol":          symbol,
        "direction":       direction,
        "mentioned_price": mentioned_price,
    }


def parse_message(text: str):
    """
    Main parser entry point. Tries detail first, then instant.
    Returns parsed signal dict or None.
    """
    if not text:
        return None

    # Detail signals are more specific -- try first
    detail = parse_detail_signal(text)
    if detail:
        return detail

    # Fall back to instant signal
    instant = parse_instant_signal(text)
    if instant:
        return instant

    return None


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

        # SL management: track groups of open positions
        self.active_groups = []

        # Pending limit/stop orders awaiting fill or 2-min cancel
        self.pending_limits = []

        # Case 1: positions opened on instant signal, awaiting detail update
        # {"tickets": [...], "direction": str, "symbol": str, "timestamp": datetime}
        self.pending_detail = None

    # ── Connection ──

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

        self.initial_balance = 15000.00  # account.balance
        self.initialized = True

        log.info(f"MT5 Connected | Account: {account.login} | "
                 f"Balance: ${account.balance:.2f} | Server: {account.server}")
        return True

    def disconnect(self):
        if self.initialized:
            self.mt5.shutdown()
            self.initialized = False

    # ── Safety checks ──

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

    def _preflight_checks(self, symbol, direction, entry_for_log) -> bool:
        """Run all safety checks. Returns True if OK to trade."""
        if not self.initialized:
            log.error("MT5 not initialized")
            return False
        if self.dd_breached:
            log.error("Max drawdown breached -- bot disabled")
            return False

        self._reset_daily()

        if self._check_max_drawdown():
            self._log_skip(symbol, direction, entry_for_log, "Max drawdown breached")
            return False
        if self._check_daily_loss():
            self._log_skip(symbol, direction, entry_for_log, "Daily loss limit hit")
            return False
        if MAX_SIGNALS_PER_DAY > 0 and self.signals_today >= MAX_SIGNALS_PER_DAY:
            log.warning(f"Signal limit reached ({MAX_SIGNALS_PER_DAY}/day)")
            self._log_skip(symbol, direction, entry_for_log, f"Signal limit {MAX_SIGNALS_PER_DAY}/day")
            return False
        if symbol not in ALLOWED_SYMBOLS:
            log.info(f"{symbol} not in allowed list")
            self._log_skip(symbol, direction, entry_for_log, f"Symbol {symbol} not allowed")
            return False

        return True

    def _log_skip(self, symbol, direction, entry, reason):
        journal.log_trade({
            "account_label": self.account_label,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "signal_time": datetime.now().strftime("%H:%M:%S"),
            "symbol": symbol,
            "direction": direction,
            "signal_entry": entry,
            "status": "SKIPPED",
            "signals_today": self.signals_today,
            "comment": reason,
        })

    # ── Lot sizing ──

    def _calc_lots(self, symbol: str, sl_distance: float, risk_pct: float) -> float:
        mt5 = self.mt5
        account = mt5.account_info()
        info = mt5.symbol_info(symbol)

        if not account or not info or sl_distance <= 0:
            return info.volume_min if info else 0.01

        risk_money = self.initial_balance * risk_pct / 100.0
        tick_value = info.trade_tick_value
        tick_size  = info.trade_tick_size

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

    # ══════════════════════════════════════════════════════════
    # CASE 1: INSTANT ENTRY (enter now, update TP/SL later)
    # ══════════════════════════════════════════════════════════

    def execute_instant_signal(self, signal: dict) -> list:
        """
        Enter 9 market trades immediately with default SL, no TP.
        Returns list of position tickets, or empty list on failure.
        """
        symbol    = signal["symbol"]
        direction = signal["direction"]
        price_hint = signal.get("mentioned_price")

        if not self._preflight_checks(symbol, direction, price_hint or "MARKET"):
            return []

        mt5 = self.mt5
        if not mt5.symbol_select(symbol, True):
            log.error(f"Can't select {symbol}")
            return []

        tick = mt5.symbol_info_tick(symbol)
        info = mt5.symbol_info(symbol)
        if not tick or not info:
            log.error(f"Can't get tick/info for {symbol}")
            return []

        if info.spread > MAX_SPREAD_POINTS:
            log.warning(f"Spread too wide: {info.spread}pts (max {MAX_SPREAD_POINTS})")
            self._log_skip(symbol, direction, "MARKET", f"Spread {info.spread}pts > {MAX_SPREAD_POINTS}")
            return []

        point  = info.point
        digits = info.digits
        price  = tick.ask if direction == "BUY" else tick.bid

        # Default SL: 15 points from current price
        if direction == "BUY":
            default_sl = round(price - DEFAULT_SL_POINTS, digits)
        else:
            default_sl = round(price + DEFAULT_SL_POINTS, digits)

        sl_distance = DEFAULT_SL_POINTS
        risk_per_trade = RISK_PER_SIGNAL / NUM_TRADES
        lots = self._calc_lots(symbol, sl_distance, risk_per_trade)
        account_now = mt5.account_info()

        log.info(f"═══ CASE 1: INSTANT ENTRY ═══")
        log.info(f"  {direction} {symbol} @ MARKET ({price}) | "
                 f"Default SL: {default_sl} ({DEFAULT_SL_POINTS}pts) | "
                 f"Lots: {lots} x {NUM_TRADES} trades | "
                 f"Risk/trade: {risk_per_trade:.4f}%")

        order_type = mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL
        tickets = []

        for i in range(NUM_TRADES):
            # Refresh price for each order
            tick = mt5.symbol_info_tick(symbol)
            if tick:
                price = tick.ask if direction == "BUY" else tick.bid

            request = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       symbol,
                "volume":       lots,
                "type":         order_type,
                "price":        round(price, digits),
                "sl":           default_sl,
                "tp":           0.0,  # No TP yet -- will be set when details arrive
                "deviation":    30,
                "magic":        999888,
                "comment":      f"TG_INST_T{i+1}",
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": mt5.ORDER_FILLING_FOK,
            }

            result = mt5.order_send(request)

            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                fill_price = result.price
                slippage = round(abs(fill_price - price), digits)
                tickets.append(result.order)

                log.info(f"  [OK] Trade {i+1}/{NUM_TRADES} | "
                         f"Ticket #{result.order} @ {fill_price} | "
                         f"{lots} lots | SL:{default_sl} | Slip:{slippage}")

                journal.log_trade({
                    "account_label":  self.account_label,
                    "timestamp":      datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "signal_time":    datetime.now().strftime("%H:%M:%S"),
                    "symbol":         symbol,
                    "direction":      direction,
                    "signal_entry":   price,
                    "fill_price":     fill_price,
                    "slippage":       slippage,
                    "sl":             default_sl,
                    "tp":             "",
                    "tp_number":      f"T{i+1}",
                    "lots":           lots,
                    "order_type":     "MARKET",
                    "ticket":         result.order,
                    "status":         "INSTANT_FILLED",
                    "risk_pct":       round(risk_per_trade, 4),
                    "balance_at_trade": round(account_now.balance, 2),
                    "equity_at_trade":  round(account_now.equity, 2),
                    "signals_today":  self.signals_today + 1,
                    "comment":        "Case1 instant - awaiting detail update",
                })
            else:
                error_msg = result.comment if result else str(mt5.last_error())
                error_code = result.retcode if result else 0
                log.error(f"  [FAIL] Trade {i+1}/{NUM_TRADES} | Code: {error_code} -- {error_msg}")

                if len(tickets) == 0:
                    log.error("  First trade failed -- aborting instant signal")
                    return []

        if tickets:
            self.signals_today += 1
            log.info(f"  Instant entry complete: {len(tickets)}/{NUM_TRADES} trades | "
                     f"Awaiting detail message for TP/SL update...")

        return tickets

    # ══════════════════════════════════════════════════════════
    # CASE 1 CONTINUED: UPDATE POSITIONS WITH REAL TP/SL
    # ══════════════════════════════════════════════════════════

    def update_instant_positions(self, tickets: list, detail: dict):
        """
        Called when detail message arrives after an instant signal.
        Updates SL on all positions, assigns individual TPs.
        """
        mt5 = self.mt5
        symbol    = detail["symbol"]
        direction = detail["direction"]
        sl        = detail["sl"]
        tps       = detail["tps"]
        info      = mt5.symbol_info(symbol)

        if not info:
            log.error(f"Can't get symbol info for {symbol}")
            return

        digits = info.digits

        log.info(f"═══ CASE 1: UPDATING POSITIONS WITH DETAILS ═══")
        log.info(f"  Real SL: {sl} | TPs: {tps}")

        group_tickets = []
        group_tps = []

        for i, ticket in enumerate(tickets):
            # Check position still exists
            pos = mt5.positions_get(ticket=ticket)
            if not pos or len(pos) == 0:
                log.warning(f"  Position #{ticket} no longer open -- skipping")
                continue

            # Determine TP for this position
            tp = tps[i] if i < len(tps) else 0.0

            request = {
                "action":   mt5.TRADE_ACTION_SLTP,
                "symbol":   symbol,
                "position": ticket,
                "sl":       round(sl, digits),
                "tp":       round(tp, digits) if tp else 0.0,
            }

            result = mt5.order_send(request)

            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                tp_label = f"TP{i+1}={tp}" if tp else "no TP"
                log.info(f"  [OK] #{ticket} updated | SL:{sl} | {tp_label}")

                group_tickets.append(ticket)
                if tp:
                    group_tps.append(tp)

                journal.log_trade({
                    "timestamp":    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "symbol":       symbol,
                    "direction":    direction,
                    "sl":           sl,
                    "tp":           tp if tp else "",
                    "tp_number":    f"TP{i+1}" if tp else f"T{i+1}",
                    "ticket":       ticket,
                    "status":       "DETAIL_UPDATED",
                    "comment":      f"Case1 detail update | SL:{sl} TP:{tp}",
                })
            else:
                err = result.comment if result else str(mt5.last_error())
                log.error(f"  [FAIL] #{ticket} update failed: {err}")

        # Register for SL management (breakeven on TP hit)
        if len(group_tickets) > 1:
            entry_avg = detail["entry"]
            self.active_groups.append({
                "tickets":   group_tickets,
                "tps":       group_tps,
                "entry":     entry_avg,
                "direction": direction,
                "symbol":    symbol,
                "sl_moved":  [False] * len(group_tickets),
            })
            log.info(f"  Registered {len(group_tickets)} positions for SL management")

    # ══════════════════════════════════════════════════════════
    # CASE 2: RANGE SIGNAL (single message, full details)
    # ══════════════════════════════════════════════════════════

    def execute_range_signal(self, signal: dict) -> bool:
        """
        Enter trades based on entry range check:
        - Price within range -> market orders
        - Price outside range -> pending orders at midpoint (2min expiry)
        """
        symbol    = signal["symbol"]
        direction = signal["direction"]
        entry_mid = signal["entry"]
        entry_low = signal["entry_low"]
        entry_high = signal["entry_high"]
        sl        = signal["sl"]
        tps       = signal["tps"]

        if not self._preflight_checks(symbol, direction, entry_mid):
            return False

        mt5 = self.mt5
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
            self._log_skip(symbol, direction, entry_mid, f"Spread {info.spread}pts > {MAX_SPREAD_POINTS}")
            return False

        point  = info.point
        digits = info.digits
        current = tick.ask if direction == "BUY" else tick.bid

        # ── Determine order mode ──
        price_in_range = entry_low <= current <= entry_high

        if price_in_range:
            order_mode = "MARKET"
        else:
            # Pending order at midpoint
            if direction == "BUY":
                if current > entry_mid:
                    order_mode = "LIMIT"   # BUY LIMIT: price above, wait for drop
                else:
                    order_mode = "STOP"    # BUY STOP: price below, wait for rise
            else:
                if current < entry_mid:
                    order_mode = "LIMIT"   # SELL LIMIT: price below, wait for rise
                else:
                    order_mode = "STOP"    # SELL STOP: price above, wait for drop

        num_trades = len(tps)
        risk_per_trade = RISK_PER_SIGNAL / NUM_TRADES  # Always divide by 9
        sl_distance = abs(entry_mid - sl)

        log.info(f"═══ CASE 2: RANGE SIGNAL ═══")
        log.info(f"  {direction} {symbol} | Range: {entry_low}-{entry_high} | "
                 f"Mid: {entry_mid} | Current: {current}")
        log.info(f"  Mode: {order_mode} | SL: {sl} ({sl_distance:.1f}pts) | "
                 f"TPs: {tps} | Risk/trade: {risk_per_trade:.4f}%")

        trades_placed = 0
        account_now = mt5.account_info()
        group_tickets = []
        group_tps = []
        pending_tickets = []

        for i, tp in enumerate(tps):
            lots = self._calc_lots(symbol, sl_distance, risk_per_trade)

            if order_mode == "MARKET":
                tick = mt5.symbol_info_tick(symbol)
                if tick:
                    price = tick.ask if direction == "BUY" else tick.bid
                else:
                    price = current
                action = mt5.TRADE_ACTION_DEAL
                otype  = mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL
                label  = f"TP{i+1}_MKT"
            elif order_mode == "LIMIT":
                price  = round(entry_mid, digits)
                action = mt5.TRADE_ACTION_PENDING
                otype  = mt5.ORDER_TYPE_BUY_LIMIT if direction == "BUY" else mt5.ORDER_TYPE_SELL_LIMIT
                label  = f"TP{i+1}_LMT"
            else:  # STOP
                price  = round(entry_mid, digits)
                action = mt5.TRADE_ACTION_PENDING
                otype  = mt5.ORDER_TYPE_BUY_STOP if direction == "BUY" else mt5.ORDER_TYPE_SELL_STOP
                label  = f"TP{i+1}_STP"

            request = {
                "action":       action,
                "symbol":       symbol,
                "volume":       lots,
                "type":         otype,
                "price":        round(price, digits),
                "sl":           round(sl, digits),
                "tp":           round(tp, digits),
                "deviation":    30,
                "magic":        999888,
                "comment":      f"TG_{label}",
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": mt5.ORDER_FILLING_FOK,
            }

            result = mt5.order_send(request)

            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                trades_placed += 1

                if order_mode == "MARKET":
                    fill_price = result.price
                    slippage = round(abs(fill_price - price), digits)
                    group_tickets.append(result.order)
                    group_tps.append(tp)

                    log.info(f"  [OK] Trade {i+1}/{num_trades} | {label} | "
                             f"Ticket #{result.order} @ {fill_price} | "
                             f"{lots} lots | SL:{sl} TP:{tp} | Slip:{slippage}")

                    journal.log_trade({
                        "account_label":  self.account_label,
                        "timestamp":      datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "signal_time":    datetime.now().strftime("%H:%M:%S"),
                        "symbol":         symbol,
                        "direction":      direction,
                        "signal_entry":   entry_mid,
                        "fill_price":     fill_price,
                        "slippage":       slippage,
                        "sl":             sl,
                        "tp":             tp,
                        "tp_number":      f"TP{i+1}",
                        "lots":           lots,
                        "order_type":     "MARKET",
                        "ticket":         result.order,
                        "status":         "FILLED",
                        "risk_pct":       round(risk_per_trade, 4),
                        "balance_at_trade": round(account_now.balance, 2),
                        "equity_at_trade":  round(account_now.equity, 2),
                        "signals_today":  self.signals_today + 1,
                        "comment":        f"Case2 range | {label}",
                    })
                else:
                    # Pending order placed
                    pending_tickets.append(result.order)

                    log.info(f"  [{order_mode}] Trade {i+1}/{num_trades} | {label} | "
                             f"Order #{result.order} @ {price} | "
                             f"{lots} lots | SL:{sl} TP:{tp} | Expires in 2min")

                    journal.log_trade({
                        "account_label":  self.account_label,
                        "timestamp":      datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "signal_time":    datetime.now().strftime("%H:%M:%S"),
                        "symbol":         symbol,
                        "direction":      direction,
                        "signal_entry":   entry_mid,
                        "sl":             sl,
                        "tp":             tp,
                        "tp_number":      f"TP{i+1}",
                        "lots":           lots,
                        "order_type":     order_mode,
                        "ticket":         result.order,
                        "status":         f"{order_mode}_PLACED",
                        "risk_pct":       round(risk_per_trade, 4),
                        "balance_at_trade": round(account_now.balance, 2),
                        "equity_at_trade":  round(account_now.equity, 2),
                        "signals_today":  self.signals_today + 1,
                        "comment":        f"Case2 range | {label} | 2min expiry",
                    })
            else:
                error_msg = result.comment if result else str(mt5.last_error())
                error_code = result.retcode if result else 0
                log.error(f"  [FAIL] Trade {i+1}/{num_trades} | Code: {error_code} -- {error_msg}")

                if trades_placed == 0:
                    log.error("  First trade failed -- aborting signal")
                    return False

        if trades_placed > 0:
            self.signals_today += 1
            log.info(f"  Signal complete: {trades_placed}/{num_trades} trades | "
                     f"Signals today: {self.signals_today}/{MAX_SIGNALS_PER_DAY}")

            # Register market fills for SL management
            if len(group_tickets) > 1:
                self.active_groups.append({
                    "tickets":   group_tickets,
                    "tps":       group_tps,
                    "entry":     entry_mid,
                    "direction": direction,
                    "symbol":    symbol,
                    "sl_moved":  [False] * len(group_tickets),
                })
                log.info(f"  Registered {len(group_tickets)} trades for SL management")

            # Register pending orders for 2-min auto-cancel
            if pending_tickets:
                self.pending_limits.append({
                    "tickets":        pending_tickets,
                    "created":        datetime.now(),
                    "entry":          entry_mid,
                    "direction":      direction,
                    "symbol":         symbol,
                    "tps":            [tps[i] for i in range(len(pending_tickets))],
                    "order_type_str": order_mode,
                })
                log.info(f"  Registered {len(pending_tickets)} {order_mode.lower()} orders -- 2min expiry")

            return True
        return False

    # ══════════════════════════════════════════════════════════
    # MONITORS (SL management + pending order cleanup)
    # ══════════════════════════════════════════════════════════

    def monitor_positions(self):
        """When any TP hits in a group, move remaining positions' SL to breakeven."""
        if not self.initialized or not self.active_groups:
            return

        mt5 = self.mt5
        groups_to_remove = []

        for g_idx, group in enumerate(self.active_groups):
            tickets   = group["tickets"]
            tps       = group["tps"]
            direction = group["direction"]
            symbol    = group["symbol"]
            sl_moved  = group["sl_moved"]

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

            # For each closed position (TP hit), move SL to breakeven on remaining
            for closed_idx in closed_indices:
                if sl_moved[closed_idx]:
                    continue
                sl_moved[closed_idx] = True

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
                            "action":   mt5.TRADE_ACTION_SLTP,
                            "symbol":   symbol,
                            "position": open_ticket,
                            "sl":       new_sl,
                            "tp":       current_tp,
                        }
                        result = mt5.order_send(request)

                        if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                            log.info(f"  [LOCK] SL MOVED | #{open_ticket} | "
                                     f"TP{closed_idx+1} hit -> SL to BE ({new_sl})")

                            journal.log_trade({
                                "timestamp":    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "symbol":       symbol,
                                "direction":    direction,
                                "signal_entry": group["entry"],
                                "sl":           new_sl,
                                "tp":           current_tp,
                                "tp_number":    f"TP{open_idx+1}",
                                "order_type":   "SL_MODIFY",
                                "ticket":       open_ticket,
                                "status":       "SL_MOVED",
                                "comment":      f"TP{closed_idx+1} hit -> SL to BE ({new_sl})",
                            })
                        else:
                            err = result.comment if result else str(mt5.last_error())
                            log.error(f"  [FAIL] SL modify #{open_ticket}: {err}")

        for idx in sorted(groups_to_remove, reverse=True):
            self.active_groups.pop(idx)

    def monitor_pending_limits(self):
        """Cancel unfilled pending orders after 2 minutes. Register fills for SL mgmt."""
        if not self.initialized or not self.pending_limits:
            return

        mt5 = self.mt5
        now = datetime.now()
        groups_to_remove = []

        for g_idx, group in enumerate(self.pending_limits):
            tickets = group["tickets"]
            created = group["created"]
            elapsed = (now - created).total_seconds()
            otype   = group.get("order_type_str", "LIMIT")

            still_pending = []
            filled_tickets = []
            filled_tps = []

            for i, ticket in enumerate(tickets):
                order = mt5.orders_get(ticket=ticket)
                if order and len(order) > 0:
                    still_pending.append((i, ticket))
                else:
                    position = mt5.positions_get(ticket=ticket)
                    if position and len(position) > 0:
                        filled_tickets.append(ticket)
                        if i < len(group["tps"]):
                            filled_tps.append(group["tps"][i])
                        log.info(f"  [OK] {otype} order #{ticket} FILLED")

                        journal.log_trade({
                            "timestamp":    now.strftime("%Y-%m-%d %H:%M:%S"),
                            "symbol":       group["symbol"],
                            "direction":    group["direction"],
                            "signal_entry": group["entry"],
                            "fill_price":   position[0].price_open,
                            "ticket":       ticket,
                            "status":       f"{otype}_FILLED",
                            "comment":      f"Filled after {elapsed:.0f}s",
                        })

            # Register filled orders for SL management
            if len(filled_tickets) > 1:
                self.active_groups.append({
                    "tickets":   filled_tickets,
                    "tps":       filled_tps,
                    "entry":     group["entry"],
                    "direction": group["direction"],
                    "symbol":    group["symbol"],
                    "sl_moved":  [False] * len(filled_tickets),
                })

            # Cancel remaining after 2 minutes
            if elapsed >= PENDING_ORDER_EXPIRY:
                for i, ticket in still_pending:
                    cancel_request = {
                        "action": mt5.TRADE_ACTION_REMOVE,
                        "order":  ticket,
                    }
                    result = mt5.order_send(cancel_request)
                    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                        log.info(f"  [CANCEL] {otype} #{ticket} cancelled after 2min")
                        journal.log_trade({
                            "timestamp":    now.strftime("%Y-%m-%d %H:%M:%S"),
                            "symbol":       group["symbol"],
                            "direction":    group["direction"],
                            "signal_entry": group["entry"],
                            "ticket":       ticket,
                            "status":       f"{otype}_CANCELLED",
                            "comment":      "2min timeout",
                        })
                    else:
                        err = result.comment if result else str(mt5.last_error())
                        log.error(f"  [FAIL] Cancel #{ticket}: {err}")

                groups_to_remove.append(g_idx)

            elif len(still_pending) == 0:
                groups_to_remove.append(g_idx)

        for idx in sorted(groups_to_remove, reverse=True):
            self.pending_limits.pop(idx)

    def check_detail_timeout(self):
        """
        If an instant signal's detail message hasn't arrived within DETAIL_TIMEOUT_SEC,
        clear the pending state. Positions remain open with default SL.
        """
        if not self.pending_detail:
            return

        elapsed = (datetime.now() - self.pending_detail["timestamp"]).total_seconds()
        if elapsed >= DETAIL_TIMEOUT_SEC:
            tickets = self.pending_detail["tickets"]
            log.warning(f"  Detail timeout ({DETAIL_TIMEOUT_SEC}s) -- "
                        f"{len(tickets)} positions remain with default SL ({DEFAULT_SL_POINTS}pts)")
            journal.log_trade({
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "symbol":    self.pending_detail["symbol"],
                "direction": self.pending_detail["direction"],
                "status":    "DETAIL_TIMEOUT",
                "comment":   f"{len(tickets)} positions with default SL, no TPs",
            })
            self.pending_detail = None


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

        # Safe logging (strip non-ASCII for console)
        safe_text = re.sub(r'[^\x00-\x7F]+', '', text).strip()[:120]
        log.info(f"New message: {safe_text}")

        signal = parse_message(text)
        if not signal:
            log.info("Not a valid signal -- ignored")
            return

        sig_type = signal["type"]

        # ─────────────────────────────────────────────────────
        # DETAIL MESSAGE
        # ─────────────────────────────────────────────────────
        if sig_type == "DETAIL":
            # Check if this matches a pending instant signal (Case 1)
            pd = executor.pending_detail
            if (pd
                and pd["symbol"] == signal["symbol"]
                and pd["direction"] == signal["direction"]):

                elapsed = (datetime.now() - pd["timestamp"]).total_seconds()
                log.info(f"Detail message matched pending instant signal "
                         f"({elapsed:.1f}s after entry)")

                executor.update_instant_positions(pd["tickets"], signal)
                executor.pending_detail = None
            else:
                # No matching instant signal -> Case 2 (range signal)
                log.info(f"SIGNAL PARSED [CASE 2]: {signal['direction']} {signal['symbol']} | "
                         f"Range: {signal['entry_low']}-{signal['entry_high']} | "
                         f"SL: {signal['sl']} | TPs: {signal['tps']}")

                executor.execute_range_signal(signal)

        # ─────────────────────────────────────────────────────
        # INSTANT MESSAGE
        # ─────────────────────────────────────────────────────
        elif sig_type == "INSTANT":
            # If there's already a pending instant, warn and replace
            if executor.pending_detail:
                old = executor.pending_detail
                log.warning(f"New instant signal while previous still pending! "
                            f"Previous {old['direction']} {old['symbol']} "
                            f"({len(old['tickets'])} trades) left with default SL")
                executor.pending_detail = None

            log.info(f"SIGNAL PARSED [CASE 1]: {signal['direction']} {signal['symbol']} | "
                     f"Entering immediately at market...")

            tickets = executor.execute_instant_signal(signal)

            if tickets:
                executor.pending_detail = {
                    "tickets":   tickets,
                    "direction": signal["direction"],
                    "symbol":    signal["symbol"],
                    "timestamp": datetime.now(),
                }

    # ── Startup banner ──
    account = executor.mt5.account_info()
    log.info("═══════════════════════════════════════════════")
    log.info(f"  TELEGRAM -> MT5 COPIER v3.0 [{ACCOUNT_KEY}]")
    log.info("  ** TWO-CASE SIGNAL HANDLER **")
    log.info(f"  Case 1: Instant entry + detail update")
    log.info(f"  Case 2: Range check + market/pending")
    log.info(f"  ─────────────────────────────────────────")
    log.info(f"  Lot sizing:       1% / {NUM_TRADES} trades = {RISK_PER_SIGNAL/NUM_TRADES:.4f}% each")
    log.info(f"  Initial balance:  ${executor.initial_balance:.2f}")
    log.info(f"  Default SL:       {DEFAULT_SL_POINTS}pts (Case 1 instant)")
    log.info(f"  Detail timeout:   {DETAIL_TIMEOUT_SEC}s")
    log.info(f"  Pending expiry:   {PENDING_ORDER_EXPIRY}s")
    log.info(f"  Groups:           {', '.join(group_names)}")
    log.info(f"  Account:          {account.login}")
    log.info(f"  Balance:          ${account.balance:.2f}")
    log.info(f"  Daily loss cap:   {MAX_DAILY_LOSS_PCT}%")
    log.info(f"  Max drawdown:     {MAX_DRAWDOWN_PCT}%")
    log.info(f"  Max signals/day:  {MAX_SIGNALS_PER_DAY}")
    log.info(f"  Symbols:          {ALLOWED_SYMBOLS}")
    log.info(f"  SL Management:    TP hit -> move SL to BREAKEVEN")
    log.info("  Press Ctrl+C to stop")
    log.info("═══════════════════════════════════════════════")

    # ── Background monitors ──
    async def background_monitor():
        """Every 5s: check SL management, pending order timeouts, detail timeouts."""
        while True:
            try:
                executor.monitor_positions()
                executor.monitor_pending_limits()
                executor.check_detail_timeout()
            except Exception as e:
                log.error(f"Monitor error: {e}")
            await asyncio.sleep(5)

    monitor_task = asyncio.create_task(background_monitor())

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
    print("═══════════════════════════════════════════════")
    print(f"  TELEGRAM -> MT5 COPIER v3.0 [{ACCOUNT_KEY}]")
    print("═══════════════════════════════════════════════")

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
        print("\nFill in config.py with your credentials.")
    else:
        asyncio.run(run_copier())