# TradeWithRony — Angel One SmartAPI Live Terminal & Paper Trading Auto-Bot

Real-time **1-second WebSocket** intraday options & equity terminal with **T1 Nifty Index**, **T2 Stocks & Options (`★` / `★★` 9:15 EMA+Vol + OI scanner)**, and **T3 Strategy-Based Paper Trading Auto-Bot** (100% virtual money, separate Live/Simulation SQLite DBs, zero real broker orders).

## Run Locally (Windows)
1. **Desktop App (Recommended):** Double-click the **`TradeWithRony`** shortcut on your Desktop (or run `Start TradeWithRony.bat`).
   - Launches cleanly on `http://127.0.0.1:8001` in its own app window.
   - Closing the window keeps the background Paper Trading Auto-Bot alive; use **`Stop TradeWithRony`** shortcut to stop it.
2. **Manual Run:**
   ```powershell
   python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
   ```
   Or double-click `start_app.bat`.
3. Open `http://127.0.0.1:8001` (`?terminal=1`, `?terminal=2`, `?terminal=3`).
4. By default, it runs in **1s Live Simulation Mode** (`data/paper_trading_sim.db`).
5. Add Angel One SmartAPI keys via **Angel One API Setup** (or copy `.env.example` to `.env`) to run in **Live Mode** (`data/paper_trading_live.db`).

## Tests
```powershell
python -m unittest tests.test_paper_engine -v
```

## Deploy Live on a Domain (VPS / Ubuntu + Nginx)
1. Copy this folder to your VPS (e.g. `/var/www/traadewithrony`).
2. Install dependencies: `pip install -r requirements.txt`.
3. Create `.env` from `.env.example` and **always set `APP_AUTH_USER` & `APP_AUTH_PASS`** to protect your live domain.
4. Run Uvicorn with `systemd` on `127.0.0.1:8001` and configure **Nginx** reverse proxy with WebSocket support (`Upgrade` / `Connection "upgrade"` headers) and Certbot SSL (`https://yourdomain.com`).
