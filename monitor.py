"""Pluxee Transaction Monitor — Web Push Notifications.

Periodically checks for new Pluxee transactions using the official Mobile API
and sends web push notifications, including the transaction details
and exact remaining balance.

Usage:
    python monitor.py              # Run with .env config
    python monitor.py --once       # Single check (useful for cron)
    python monitor.py --test       # Send a test notification
"""

import os
import sys
import json
import time
import signal
import argparse
import logging
from datetime import datetime, timezone

import requests

# Add project root to path
sys.path.insert(0, os.path.dirname(__file__))
from pluxee_api import fetch_all, PluxeeAuthError, PluxeeConnectionError
import history_store
import cloud_store
import push_notifications

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

if os.getenv("RENDER"):
    DATA_DIR = "/tmp/pluxee-data"
else:
    DATA_DIR = os.path.join(os.path.dirname(__file__), "data")

STATE_FILE = os.path.join(DATA_DIR, "transactions.json")
OUTAGE_FILE = os.path.join(DATA_DIR, "outage_state.json")
PID_FILE = os.path.join(DATA_DIR, "monitor.pid")
LOG_FILE = os.path.join(DATA_DIR, "monitor.log")

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

os.makedirs(DATA_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("pluxee-monitor")

# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def load_config():
    """Load configuration from environment variables (supports .env via dotenv)."""
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    except ImportError:
        pass

    api_claim = os.getenv("PLUXEE_API_CLAIM", "").strip()
    card_id = os.getenv("PLUXEE_CARD_ID", "").strip()
    benefit_id = os.getenv("PLUXEE_BENEFIT_ID", "").strip()
    interval = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))

    if not api_claim or not card_id or not benefit_id:
        log.error("PLUXEE_API_CLAIM, PLUXEE_CARD_ID, and PLUXEE_BENEFIT_ID must be configured")
        sys.exit(1)

    return {
        "api_claim": api_claim,
        "card_id": card_id,
        "benefit_id": benefit_id,
        "interval": interval,
    }

# ---------------------------------------------------------------------------
# State management
# ---------------------------------------------------------------------------

def load_state():
    """Load the last-known state from disk."""
    if cloud_store.enabled():
        return cloud_store.load_state()
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            log.warning(f"Could not load state from disk: {e}")

    return None


def save_state(balance, transactions, stale_skip_count=0):
    """Persist private state locally and in Supabase; never export public data."""
    os.makedirs(DATA_DIR, exist_ok=True)
    existing_history = history_store.load_history(DATA_DIR)
    all_transactions = history_store.merge_transactions(existing_history, transactions)
    history_store.save_history(DATA_DIR, all_transactions)

    fingerprints = [_tx_fingerprint(tx) for tx in all_transactions]
    state = {
        "last_check": datetime.now(timezone.utc).isoformat(),
        "balance": balance,
        "transactions": all_transactions,
        "fingerprints": fingerprints,
        "tx_count": len(all_transactions),
        "stale_skip_count": stale_skip_count,
    }
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

    if cloud_store.enabled():
        cloud_store.save_state(state)


def _tx_fingerprint(tx):
    """Create a unique fingerprint for a transaction."""
    return history_store.tx_fingerprint(tx)


# ---------------------------------------------------------------------------
# Outage detection
# ---------------------------------------------------------------------------

def _looks_like_outage(current_balance, current_txs, prev_state):
    """Detect if the API response looks like a system outage rather than real data."""
    if prev_state is None:
        return False

    prev_tx_count = prev_state.get("tx_count", len(prev_state.get("transactions", [])))
    prev_balance = prev_state.get("balance", {})
    prev_total = sum(prev_balance.values())
    current_total = sum(current_balance.values())

    if prev_tx_count > 0 and prev_total > 0 and len(current_txs) == 0 and current_total == 0:
        return True

    if prev_total > 1.0 and current_total == 0 and len(current_txs) == 0:
        return True

    return False


def _load_outage_state():
    """Load outage tracking state from disk."""
    if not os.path.exists(OUTAGE_FILE):
        return None
    try:
        with open(OUTAGE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None


def _save_outage_state(prev_balance):
    """Save outage state to disk."""
    os.makedirs(DATA_DIR, exist_ok=True)
    state = {
        "detected_at": datetime.now(timezone.utc).isoformat(),
        "notification_sent": False,
        "last_good_balance": prev_balance,
    }
    with open(OUTAGE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    return state


def _mark_outage_notified():
    """Mark that outage notification was sent."""
    outage = _load_outage_state()
    if outage:
        outage["notification_sent"] = True
        with open(OUTAGE_FILE, "w", encoding="utf-8") as f:
            json.dump(outage, f, indent=2, ensure_ascii=False)


def _clear_outage_state():
    """Clear outage file on recovery."""
    try:
        os.remove(OUTAGE_FILE)
    except OSError:
        pass

# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------

def notify_transaction(tx, balance_after):
    """Send a push notification for a single transaction (payment or recharge)."""
    push_notifications.send_transaction_notification(tx, balance_after)


def send_test_notification():
    """Send a test notification to every registered device."""
    push_notifications.send_test_push_notification()

# ---------------------------------------------------------------------------
# PID management
# ---------------------------------------------------------------------------

def write_pid():
    """Write current PID to file."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(PID_FILE, "w") as f:
        f.write(str(os.getpid()))


def read_pid():
    """Read PID from file."""
    if not os.path.exists(PID_FILE):
        return None
    try:
        with open(PID_FILE, "r") as f:
            return int(f.read().strip())
    except (ValueError, IOError):
        return None


def remove_pid():
    """Remove PID file."""
    try:
        os.remove(PID_FILE)
    except OSError:
        pass


def is_monitor_running():
    """Check if monitor process is running."""
    pid = read_pid()
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        remove_pid()
        return False

# ---------------------------------------------------------------------------
# Core check logic
# ---------------------------------------------------------------------------

_last_auth_notif_time = 0


def check_for_new_transactions(config):
    """Check Pluxee for new transactions via Mobile API and notify."""
    global _last_auth_notif_time
    log.info("Checking for new transactions via Pluxee Mobile API...")

    try:
        result = fetch_all(config["api_claim"], config["card_id"], config["benefit_id"], num=100)
        _last_auth_notif_time = 0  # Reset cooldown on successful fetch
    except PluxeeAuthError as e:
        log.error(f"Authentication error: {e}")
        now = time.time()
        # Cooldown: send auth notification at most once every 12 hours to prevent spamming
        if now - _last_auth_notif_time > 43200:
            _last_auth_notif_time = now
            push_notifications.send_auth_expired_notification()
        return 0, None
    except PluxeeConnectionError as e:
        log.warning(f"Connection error / server outage: {e}")
        return 0, None
    except Exception as e:
        log.error(f"Unexpected API error: {e}")
        return 0, None

    current_balance = result["balance"]
    current_txs = result["transactions"]
    total = sum(current_balance.values())

    log.info(f"Fetched {len(current_txs)} transactions. Current balance: €{total:.2f}")

    prev_state = load_state()

    if prev_state is None:
        log.info("First run — saving initial state (no notifications sent)")
        save_state(current_balance, current_txs)
        return 0, current_balance

    # Outage detection
    outage_state = _load_outage_state()
    if _looks_like_outage(current_balance, current_txs, prev_state):
        if outage_state is None:
            prev_balance = prev_state.get("balance", {})
            outage_state = _save_outage_state(prev_balance)
            log.warning("⚠️ Outage detected! API returned empty data. Skipping notifications.")
            prev_total = sum(prev_balance.values())
            push_notifications.send_outage_notification(prev_total)
            _mark_outage_notified()
        else:
            log.warning("⚠️ Outage still ongoing. Skipping check.")
        return 0, None

    # Recovery from outage
    if outage_state is not None:
        log.info("✅ System recovered! Reconciling state silently.")
        _clear_outage_state()
        push_notifications.send_recovery_notification(total)
        save_state(current_balance, current_txs)
        return 0, current_balance

    # Recompute identities from stored transactions to migrate legacy fingerprints.
    prev_fingerprints = {_tx_fingerprint(tx) for tx in prev_state.get("transactions", [])}
    current_fingerprints = set(_tx_fingerprint(tx) for tx in current_txs)

    new_fingerprints = current_fingerprints - prev_fingerprints
    new_txs = []
    for tx in current_txs:
        fp = _tx_fingerprint(tx)
        if fp in new_fingerprints:
            new_txs.append(tx)
            new_fingerprints.remove(fp)

    # Guard: only notify for transactions that are chronologically new (>= latest known date).
    # Older historical transactions being accumulated/backfilled will be saved silently.
    prev_tx_list = prev_state.get("transactions", [])
    if prev_tx_list:
        latest_prev_date = history_store._parse_tx_date(prev_tx_list[0])
        notify_txs = [
            tx for tx in new_txs
            if history_store._parse_tx_date(tx) >= latest_prev_date
        ]
    else:
        notify_txs = []

    prev_balance = prev_state.get("balance", {})
    prev_total = sum(prev_balance.values()) if prev_balance else total
    if notify_txs:
        log.info(f"Found {len(notify_txs)} new transaction(s) to notify!")
        for tx in reversed(notify_txs):
            if not tx.get("is_rejected"):
                notify_transaction(tx, total)
    else:
        log.info(f"No new notifications required ({len(new_txs)} historical records merged silently).")

    # Check for balance changes without transactions
    balance_changed = False
    if abs(total - prev_total) > 0.01 and not new_txs:
        if total == 0 and prev_total > 1.0:
            log.warning("Balance dropped to €0.00 with no new transactions — skipping glitch.")
            return 0, None

        # A balance correction alone does not prove a purchase or top-up.
        # Persist it silently; movement notifications carry verified amounts.
        balance_changed = True

    # Save updated state ONLY if there are new transactions or balance changed
    metadata_changed = history_store.merge_transactions(
        prev_state.get("transactions", []), current_txs
    ) != prev_state.get("transactions", [])
    if new_txs or balance_changed or metadata_changed:
        log.info("State changed — updating persistent files.")
        save_state(current_balance, current_txs)
    else:
        log.info("State unchanged — skipping file update to prevent redundant git commits.")

    return len(new_txs), current_balance

# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

_running = True

def _handle_signal(signum, frame):
    global _running
    log.info("Received stop signal. Shutting down...")
    _running = False


def run_loop(config):
    """Run the monitor in a continuous loop."""
    global _running

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    write_pid()
    interval = config["interval"]

    log.info(f"Monitor started (PID: {os.getpid()}, interval: {interval}s)")

    last_check_time = 0
    last_ping_time = time.time()

    try:
        while _running:
            now = time.time()
            if now - last_check_time >= interval:
                try:
                    check_for_new_transactions(config)
                except Exception as e:
                    log.error(f"Check failed: {e}")
                last_check_time = time.time()

            # Keep-alive ping for Render 24/7 continuous operation (every 10 minutes)
            if now - last_ping_time >= 600:
                last_ping_time = time.time()
                ping_url = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("SELF_PING_URL")
                if ping_url:
                    try:
                        requests.get(f"{ping_url.rstrip('/')}/ping", timeout=10)
                        log.info("Keep-alive ping sent to %s", ping_url)
                    except Exception as e:
                        log.debug("Keep-alive ping failed: %s", e)

            time.sleep(2)
    finally:
        remove_pid()
        log.info("Monitor stopped.")

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Pluxee Transaction Monitor")
    parser.add_argument("--once", action="store_true", help="Run a single check and exit")
    parser.add_argument("--test", action="store_true", help="Send a test notification and exit")
    parser.add_argument("--status", action="store_true", help="Check if the monitor is running")
    parser.add_argument("--stop", action="store_true", help="Stop a running monitor")
    args = parser.parse_args()

    config = load_config()

    if args.test:
        log.info("Sending test notification...")
        send_test_notification()
        return

    if args.status:
        if is_monitor_running():
            pid = read_pid()
            print(f"Monitor is running (PID: {pid})")
        else:
            print("Monitor is not running")
        return

    if args.stop:
        pid = read_pid()
        if pid and is_monitor_running():
            os.kill(pid, signal.SIGTERM)
            print(f"Sent stop signal to monitor (PID: {pid})")
        else:
            print("Monitor is not running")
            remove_pid()
        return

    if args.once:
        count, balance = check_for_new_transactions(config)
        if balance:
            total = sum(balance.values())
            print(f"Check complete. {count} new transaction(s). Balance: €{total:.2f}")
        return

    if is_monitor_running():
        pid = read_pid()
        log.error(f"Monitor is already running (PID: {pid}). Use --stop first.")
        sys.exit(1)

    run_loop(config)


if __name__ == "__main__":
    main()
