# Deploy Trade Web on a GoDaddy VPS — https://srinivasmunigala.in

This runs the **same app** as on the PC: the same code, scans, History captures,
Index intraday trade checks and Telegram alerts. Two things are different because it's on the internet:

| On the PC | On the VPS |
|---|---|
| `http://127.0.0.1:5000`, reachable only from this computer | `https://srinivasmunigala.in`. The browser asks for a **website login** first |
| You start it with `run.bat` | It runs as a Linux service: starts at boot and restarts itself if it stops |

> GoDaddy's **Node.js Hosting** and **cPanel shared hosting** can't run this app. The first doesn't run Python. The second stops apps that are idle, so the 09:20 scans, 10:30 / 14:30 captures and Telegram alerts would be missed. Use a **VPS**.

---

## 1. What you need

- A **GoDaddy VPS** running **Ubuntu 24.04 LTS**. The smallest plan (1 vCPU, 2 GB RAM) is enough. Note its **IP address** and the SSH login user and password from the GoDaddy VPS dashboard.
- The domain **srinivasmunigala.in** in GoDaddy (DNS Management).
- On the PC: `fyersLogin.txt` and `telegram.txt` (the same files the app uses now).

## 2. Point the domain at the VPS

GoDaddy → **My Products → srinivasmunigala.in → DNS → DNS Records**:

| Type | Name | Value | TTL |
|---|---|---|---|
| A | `@` | *VPS IP address* | 1 hour |
| A | `www` | *VPS IP address* | 1 hour |

Replace any existing `@` A record, and any `www` CNAME (a name can't have both a CNAME and an A record).

> If **srinivasmunigala.in already has a website you want to keep**, don't change `@`. Add only `A  trade → VPS IP` and use `trade.srinivasmunigala.in` everywhere below instead of the two names.

Check (on the PC, after a few minutes): `nslookup srinivasmunigala.in` should show the VPS IP.

If your VPS dashboard has a firewall, allow inbound **22 (SSH), 80 and 443** there.

## 3. Build and upload (on the PC, in the project folder)

```powershell
py build_package.py                       # tests + dist\TradeWeb-1.0.1.zip
scp dist\TradeWeb-1.0.1.zip fyersLogin.txt telegram.txt USER@VPS_IP:~
```

To keep the History you've collected on the PC, also upload the data folder:

```powershell
scp -r data USER@VPS_IP:~
```

## 4. Install (on the VPS)

```powershell
ssh USER@VPS_IP
```

```bash
sudo apt-get install -y unzip
unzip -q TradeWeb-1.0.1.zip
mv fyersLogin.txt telegram.txt TradeWeb-1.0.1/
[ -d data ] && mv data/* TradeWeb-1.0.1/data/     # only if you uploaded data
sudo bash TradeWeb-1.0.1/deploy/godaddy-vps/install.sh srinivasmunigala.in www.srinivasmunigala.in
```

The script asks for three things:
1. **Login name** for the website (default `trader`).
2. **Password**, twice. Use a long one you don't use anywhere else.
3. An **e-mail** for certificate expiry notices (optional).

It then installs Python 3.13 (the version the app was tested with) and the exact package versions from `requirements.lock.txt`. It also sets up the service, the firewall, the HTTPS certificate (Let's Encrypt, renewed automatically) and the password page, and checks that the app answers.

Open **https://srinivasmunigala.in**, sign in, and the dashboard appears.

**Then stop the copy on the PC.** If both run, you get every Telegram alert twice, and they share one Fyers API daily budget.

## 5. Everyday commands (on the VPS)

```bash
sudo systemctl status tradeweb            # running?
sudo journalctl -u tradeweb -f            # live log (Ctrl+C to leave)
sudo tail -f /opt/tradeweb/app/logs/app.log
sudo systemctl restart tradeweb
```

Change the website password:
```bash
sudo htpasswd -B /etc/nginx/tradeweb.htpasswd trader
```

Replace Fyers or Telegram credentials (upload the new file to `~` first):
```bash
sudo install -m 640 -o root -g tradeweb ~/fyersLogin.txt /opt/tradeweb/app/fyersLogin.txt && rm ~/fyersLogin.txt
sudo systemctl restart tradeweb
```
(Use the same commands with `telegram.txt` for Telegram.)

## 6. Upgrade to a new version

Upgrade after 15:30 or at the weekend. The app stops for a few minutes while Python packages are reinstalled.

```powershell
py build_package.py
scp dist\TradeWeb-1.0.2.zip USER@VPS_IP:~
```
```bash
unzip -q TradeWeb-1.0.2.zip
sudo bash TradeWeb-1.0.2/deploy/godaddy-vps/install.sh srinivasmunigala.in www.srinivasmunigala.in
```
Upgrading keeps the data, logs, credentials, website password and certificate. To roll back, run the previous version's `install.sh` the same way.

## 7. Backup

Everything the app has collected is in `/opt/tradeweb/app/data`. To copy it to the PC:
```bash
sudo tar czf ~/tradeweb-data.tgz -C /opt/tradeweb/app data && sudo chown $USER ~/tradeweb-data.tgz
```
```powershell
scp USER@VPS_IP:~/tradeweb-data.tgz .
```

## 8. How the credentials are protected

- `fyersLogin.txt` and `telegram.txt` are kept at `/opt/tradeweb/app/`, owned by `root`, group `tradeweb`, mode `640`. Only root and the app's own service account can read them. The script deletes the uploaded copies.
- The Fyers access token and all data are in `data/` (mode `700`, readable only by the service account).
- The app runs as the unprivileged `tradeweb` user and can write only to `data/` and `logs/`. Its code is read-only to it.
- Secrets are never in the package (`build_package.py` refuses to build if it finds any), never shown on a page, and never written to the app log.
- The website login is stored as a bcrypt hash. Five wrong passwords in 10 minutes block that address for an hour (fail2ban). All traffic is HTTPS (TLS 1.2/1.3, HSTS).
- The app itself listens only on `127.0.0.1:5000`. Its existing host and cross-site checks stay on, and the public name is allowed through the `TRADE_WEB_ALLOWED_HOSTS` setting in the service.
- The firewall allows only SSH, HTTP (redirects to HTTPS) and HTTPS.

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `certificate failed` during install | DNS doesn't point to the VPS yet, or ports 80/443 are closed in the GoDaddy firewall. Fix that, wait a few minutes, run `install.sh` again |
| Browser keeps asking for the password | Wrong login. After 5 tries the address is blocked for 1 hour (`sudo fail2ban-client set nginx-http-auth unbanip YOUR_IP`) |
| `502 Bad Gateway` | App not running: `sudo systemctl status tradeweb`, `sudo journalctl -u tradeweb -n 50` |
| `400 Bad Request` | You opened it by IP address or another name. Use the domain, or rerun `install.sh` with every name you use |
| "credentials missing" page | `fyersLogin.txt` isn't in `/opt/tradeweb/app` (see section 5) |
| Telegram test says not configured | `telegram.txt` isn't in `/opt/tradeweb/app` (see section 5) |
