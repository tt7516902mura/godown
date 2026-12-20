# godown

A small terminal tool that downloads a [gofile.io](https://gofile.io) link and packs the files into a single ZIP.

Paste a link, pick the files you want, press ENTER, and watch the progress bar.

```
GODOWN  /  GOFILE TERMINAL  v1.0
----------------------------------------------------------------
SERVICE       gofile.io
OUTPUT        C:\Users\you\Downloads
SORT          As listed by gofile
STATUS        AWAITING URL

SOURCE URL > https://gofile.io/d/XXXXXX

STATUS        CONNECTING
CONTENT       my-files
FILES         5 files, 7.0 MB
STATUS        CONTENT LOADED

  NO       SIZE  NAME
  --------------------------------------------------------------
   1     2.9 MB  zebra.mp4
   2     1.1 MB  File10.txt
   3   585.9 KB  file2.txt
   4     2.3 MB  report.pdf
   5    87.9 KB  report.pdf

Pick files by number, e.g. 1,3,5-8. Press ENTER for all.
Type name or size to sort the list (type it again to reverse).
SELECT > 2-4

SELECTED      3 of 5 files, 4.0 MB
OUTPUT        C:\Users\you\Downloads
ZIP           XXXXXX.zip
COMPRESSION   None (fast)
STATUS        READY

100% ████████████████████████  Done

STATUS        DELIVERED
SAVED         C:\Users\you\Downloads\XXXXXX.zip
SIZE          4.0 MB
```

## Features

- Pick only the files you want, by number (`1,3,5-8`)
- Sort the list by name or by size, right from the prompt
- Progress bar with a percentage while downloading and while creating the ZIP
- Change the output folder, ZIP name and compression before you start
- Files with the same name are numbered automatically: `report.pdf`, `report (1).pdf`, ...
- The folder structure of the link is kept inside the ZIP
- Password-protected links are supported
- No ZIP compression by default, which is much faster for videos and images

## Requirements

- Python 3.9 or newer (tested on Python 3.12)
- The [`requests`](https://pypi.org/project/requests/) package

## Install

```bash
git clone https://github.com/tt7516902mura/godown.git
cd godown
pip install -r requirements.txt
```

## Usage

Run it without arguments and it asks for the link:

```bash
python cli.py
```

Or pass the link directly. The full URL or just the ID both work:

```bash
python cli.py https://gofile.io/d/XXXXXX
python cli.py XXXXXX
```

### Walkthrough

1. Enter the link. The file list appears.
2. At `SELECT >`, enter file numbers such as `1,3,5-8`, or press ENTER for all files.
   Type `name` or `size` to sort the list. Type the same word again to reverse the order.
3. Check the summary. To change a setting, type a key and press ENTER:

   | Key | Setting |
   | --- | --- |
   | `o` | Output folder |
   | `n` | ZIP name |
   | `c` | Compression on / off |

4. Press ENTER on an empty line to start. A progress bar shows the percentage until the ZIP is saved.

When you change a setting or the sort order, the screen is updated in place instead of printing the same block again.

### Options

| Option | Description | Default |
| --- | --- | --- |
| `url` | gofile link or ID | asked for |
| `-p`, `--password PASSWORD` | Password of the link | asked for if needed |
| `-o`, `--output FOLDER` | Folder to save the ZIP in | current folder |
| `-n`, `--name NAME` | ZIP name, without `.zip` | the link ID |
| `-s`, `--sort {name,size}` | Sort the list: `name` is A-Z, `size` is biggest first | as listed by gofile |
| `-r`, `--reverse` | Reverse the order chosen with `--sort` | off |
| `-a`, `--all` | Download every file without asking | off |
| `-l`, `--list` | Only show the file list, download nothing | off |
| `--compress` | Compress the ZIP (slower, and videos and images hardly get smaller) | off |
| `--no-color` | Turn off colours (also off when the `NO_COLOR` variable is set) | off |

### Examples

```bash
# Everything, no questions, saved to a folder
python cli.py XXXXXX -a -o ~/Downloads

# Biggest files first, custom ZIP name
python cli.py XXXXXX -s size -n holiday-videos

# Only look at what is in the link
python cli.py XXXXXX -l

# Password-protected link
python cli.py XXXXXX -p "my password"
```

## Good to know

- **Temporary space.** Files are downloaded into your system's temporary folder first and then packed.
  At the peak you need free space of roughly twice the size you selected (the downloaded files plus the ZIP).
- **Same ZIP name.** If `XXXXXX.zip` already exists, the new one is saved as `XXXXXX (1).zip`. Nothing is overwritten.
- **Cancel safely.** Press Ctrl+C at any time. A half-written ZIP is removed.
- **Pipes and scripts.** When the output is not a terminal, colours and the progress bar are turned off, every file is downloaded, and progress is printed as a line every 10%.
- **Exit codes.** `0` on success, `1` on an error, `130` when cancelled.

## Troubleshooting

**`Error: could not reach gofile (ConnectTimeout)`**
The connection to `api.gofile.io` timed out. Check your internet connection first.
If you run the tool on a VPS or a cloud server, gofile may be blocking that server's IP address. Try it from your own computer.

**Password required or incorrect**
Pass the password with `-p`, or type it when asked.

**Colours or the in-place update look broken**
Use a modern terminal such as Windows Terminal. You can turn colours off with `--no-color`.

## Notes

This is an unofficial tool. It talks to gofile the same way the website does, so it can stop working if gofile changes its service.
Only download files you have the right to download.
