# TradeWithRony — Angel One SmartAPI Live Terminal

Real-time **1-second WebSocket** intraday options & equity terminal inspired by Angel One SmartAPI.

## Run Locally (Windows)
1. Double-click `start_app.bat` (or run):
   ```powershell
   python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
2. Open `http://localhost:8000` in your browser.
3. By default, it runs in **1s Live Simulation Mode**.
4. Whenever you are ready with your Angel One SmartAPI keys, click **Angel One API Setup** in the top-right corner (or copy `.env.example` to `.env` and fill in `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET`).

## Deploy Live on a Domain (VPS / Ubuntu + Nginx)
1. Copy this folder to your VPS (e.g. `/var/www/traadewithrony`).
2. Install dependencies: `pip install -r requirements.txt`.
3. Create `.env` from `.env.example` and set `APP_AUTH_USER` & `APP_AUTH_PASS` to protect your live domain.
4. Run Uvicorn with `systemd` on `127.0.0.1:8000` and configure **Nginx** reverse proxy with WebSocket support (`Upgrade` / `Connection "upgrade"` headers) and Certbot SSL (`https://yourdomain.com`).
