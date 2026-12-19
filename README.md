# godown

A web app that takes a gofile.io link, downloads the files, packs them into a ZIP and lets you download it from the browser.

## Features

- Check the file list first and pick only the files you want
- Sort the list by name or by size (click again to reverse the order)
- Progress bar with a percentage while the files are downloaded and the ZIP is created
- Files with the same name are numbered automatically inside the ZIP, as `name (1).ext`, `name (2).ext`, ...

## Run locally

```bash
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000`.

## Deploy to Render for free (if you want it always online)

1. Push this folder to a GitHub repository
2. Sign up at https://render.com (no credit card needed)
3. Click "New +" → "Web Service" and select the repository
4. Settings:
   - Environment: `Python 3`
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `gunicorn app:app --workers 1 --threads 8 --timeout 120 --bind 0.0.0.0:$PORT`
     (it is filled in automatically thanks to the `Procfile`)
   - Instance Type: `Free`
5. Press Deploy. After a few minutes you get a URL such as `https://<app-name>.onrender.com`

### Limits of the free plan (important)

- The service sleeps after 15 minutes without traffic. The next visit takes a little under a minute to wake it up
- Memory is limited to 512 MB and CPU to 0.1 core
- Up to 750 hours per month are free, which is normally enough for personal use

If you want it to open instantly at any time, you need a paid plan (Starter, from $7 per month) so that sleeping is disabled.

### Keeping it awake (workaround): ping it from an uptime monitor

If you want to stay on the free plan without sleeping, you can have an uptime monitoring service ping the app every few minutes
(this is not officially supported by Render, but it is widely used for personal projects):

1. Sign up for free at https://cron-job.org (or https://uptimerobot.com)
2. Create a new monitor / cron job and set the URL to `https://<app-name>.onrender.com/ping`
3. Set the interval to 5 minutes

`/ping` is a lightweight endpoint that does no ZIP processing, so it is safe to use for monitoring.
It does not guarantee that the app never sleeps, though.

### How jobs are managed

The server keeps the state of each job in memory, so do not change `--workers 1` in the Start Command
(with more workers, another process would lose track of the job).

Finished ZIPs are stored in the server's temporary folder and are deleted automatically after 2 hours even if they were never downloaded.
