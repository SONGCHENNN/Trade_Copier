# config.py

# --- Telegram Credentials ---
API_ID = 35181513
API_HASH = "c4e6549276bc169e0f5022c37b6578a4"
PHONE_NUMBER = "+6588061758"

# --- Monitoring Groups ---
# Now using a LIST of IDs to monitor multiple groups
SIGNAL_GROUPS = {
    "Verity": [-1002703780292, -1003826328671],
    "Joan": [-1002649178894]
} 

# --- Trading Accounts ---
# Dictionary to store credentials for different accounts
ACCOUNTS = {
    "PROP_FIRM_2": {
        "login": 392501, # 15k acc
        "password": "6X*x*Mk2",
        "server": "FTTrading-Server",
        "path": r"C:\trading\Prop_firm_2\MetaTrader 5\terminal64.exe"
    },
    "PROP_FIRM_1": {
        "login": 760870, # 100k acc
        "password": "$S$p3k4Q",
        "server": "FTTrading-Server",
        "path": r"C:\trading\Prop_firm\MetaTrader 5\terminal64.exe"
    },
    "JM_LIVE": {
        "login": 1150034468, # Update with your real login
        "password": "Songchen0308#",
        "server": "JustMarkets-Live2",
        "path": r"C:\trading\JM\MetaTrader 5\terminal64.exe"
    }

}