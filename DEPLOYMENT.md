# Finora deployment

Finora is a single local process: Telegram polling, SQLite and an asyncio scheduler. No web server or external queue is required.

## Windows

### First run

```
setup.bat
```

Edit `.env`, then:

```
.venv\Scripts\python.exe main.py --check
.venv\Scripts\python.exe main.py --init
run.bat
```

### Start automatically

Open PowerShell as Administrator in this folder:

```
powershell -ExecutionPolicy Bypass -File .\install-windows-task.ps1
```

This registers a Task Scheduler task named Finora that runs at boot as SYSTEM, restarts after crashes and ignores duplicate starts. Useful commands:

```
Start-ScheduledTask -TaskName Finora
Get-ScheduledTask -TaskName Finora | Get-ScheduledTaskInfo
Unregister-ScheduledTask -TaskName Finora -Confirm:$false
```

### Real 24/7 caveat

Task Scheduler cannot keep a sleeping or powered-off PC running. For continuous operation either:

- set the Windows power plan so the computer never sleeps while plugged in, or
- run Finora on an always-on machine.

After sleep or shutdown, Finora starts again and the scheduler catches up a missed daily report once. It will not send duplicate reports.

## WSL or Linux

```
bash deploy/deploy.sh
nano .env
./.venv/bin/python main.py --check
```

Install the provided user service:

```
mkdir -p ~/.config/systemd/user
cp deploy/finora.service ~/.config/systemd/user/finora.service
systemctl --user daemon-reload
systemctl --user enable --now finora
loginctl enable-linger "$USER"
```

`enable-linger` keeps the user service alive after logout. WSL itself still stops when Windows shuts down or hibernates, and may stop when the last console closes depending on configuration. Use a real Linux host or Windows Task Scheduler for dependable uptime. Check logs with:

```
journalctl --user -u finora -f
```

The service file assumes the repository is at `~/Finora`. Edit `WorkingDirectory` and `ExecStart` if it lives elsewhere.

## Health and logs

```
.venv\Scripts\python.exe main.py --check    # configuration only
.venv\Scripts\python.exe main.py --health   # DB, output, process state
```

JSON logs are written to `data/logs/finora.log` (rotated, 2 MB x 3) and to stdout. Bot tokens and API keys are redacted. Financial message bodies are not logged.

## Backup and restore

Stop Finora, then copy `data/finora.db` (and `data/output` if you want old generated files). SQLite WAL files are checkpointed on a clean close. For a live backup use:

```
.venv\Scripts\python.exe -c "from app.db import Database; from app.config import Config; c=Config.load(); d=Database(c.db_path); d.backup(c.data_dir/'finora-backup.db'); d.close()"
```

Restore by replacing `data/finora.db` while Finora is stopped.

## Updating

```
git pull
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py --init
```

Restart the service or task. Schema migrations are automatic and create a backup first.

## Secret rotation

1. Stop Finora.
2. Create a new bot token with @BotFather, or a new DeepSeek key.
3. Replace the value in `.env`.
4. Start Finora. Never paste keys into chat, logs or Git.

If Telegram reports a conflict, another process is polling the same token. Stop the duplicate instance; Finora also enforces a local single-instance lock.

## Verification

```
.venv\Scripts\python.exe -m pytest -q
```

Then send `/whoami`, record a small test expense, check `/balance`, ask for `/today`, and generate a PDF with `/export pdf report`. Delete the test transaction afterwards with the Undo button on its confirmation.
