# omaRSYNC

![omaRSYNC](preview.png)

**rsync in your Omarchy bar.** Back up folders to a USB drive or a server without
opening a terminal: Easy mode asks four plain questions, Expert mode gives you all
135 rsync options, filters and the exact command line.

![Syncing over SSH: host key, password, live progress](docs/ssh-sync.gif)

*Answering a server's host-key and password questions in the popup, then syncing.
[Watch it in full quality (MP4)](docs/ssh-sync.mp4)*

## Why

rsync is the right tool for backups, and it is also the one where a typo in
`--delete` costs you an afternoon. omaRSYNC keeps rsync in charge and takes care of
the parts that are easy to get wrong: it knows which drive is plugged in, refuses
runs that would empty your home folder, answers SSH questions in the popup instead
of a terminal, and shows you the command it is about to run.

## Features

### Easy mode

| Goals and questions | What will happen |
| --- | --- |
| ![Easy mode](docs/easy-mode.png) | ![Summary and confirmation](docs/safety-confirm.png) |

- **Four goals:** Copy, Mirror, Update, Move. Mirror and Move say in red what they
  delete.
- **How careful:** Quick compares size and date, Thorough compares checksums.
- **Safety and what to leave out:** keep a safety copy (replaced and deleted files
  are moved to `.rsync-backup/<date and time>` first, one folder per run), skip
  caches and trash, skip system junk files. Skipped junk goes from the destination
  too, so Mirror really empties a folder the source no longer has; caches and trash
  there are yours and stay.
- **Connection** (server jobs): slow connection, resume interrupted files, and a
  speed limit. A local job shows them only while one is on, so a loaded profile
  hides nothing.
- **What will happen:** the whole job in one plain paragraph, before anything runs.
- Easy mode keeps no settings of its own. It reads the same job Expert mode edits,
  so you can switch at any time.

![Clicking through the four goals](docs/easy-mode.gif)

### Expert mode

| The job | The option catalog |
| --- | --- |
| ![Expert mode](docs/expert-mode.png) | ![Options with search](docs/options.png) |

- **Presets** (Copy, Mirror, Update, Move) plus quick switches for the options you
  change most, and a bandwidth slider.
- **135 options** in seven groups, searchable by name, flag or description, with a
  *Changed* filter and a Reset button. Options implied by archive mode say so, and
  turning one off emits `--no-…`.
- **Filters tab:** ordered rules (exclude, include, protect, risk, hide, show,
  merge, dir-merge, clear), one-click excludes for `.git/`, `node_modules/`,
  `.cache/`, `*.tmp` and friends.
- **Extra arguments** are split with shell-style quoting and passed to rsync
  directly. Nothing is run through a shell.
- **The command preview** shows exactly what will run, and copies to the clipboard.

| Filters | Command preview and [profiles](#profiles-set-it-up-once-sync-forever) |
| --- | --- |
| ![Filters](docs/filters.png) | ![Command preview](docs/expert-command.png) |

### Profiles: set it up once, sync forever

Getting a backup job right takes a few minutes: the right folders, the right goal,
the filters that keep `node_modules/` out, the ssh port of your server. A
**profile** keeps all of it under one name, so from then on a backup is a single
click — or no click at all.

- **Save:** type a name under *Profiles* in the Job tab, e.g. `Photos → Backup HDD`,
  and click *Save profile*. Saving under an existing name updates that profile.
- **Load:** one click on its button fills in the whole job again — source,
  destination, goal, every option, filters, SSH settings and safe file names. The
  active profile is highlighted, and profiles work the same in Easy and Expert mode.
- **Delete:** right-click the button, then right-click again within four seconds.
- **Drives stay found:** a profile remembers a USB disk by its UUID, not by its mount
  point. Plug the disk in anywhere, load the profile, and the paths point to the
  right place.
- **Quick picks:** the paths of your profiles show up in the source and destination
  suggestions, so a new job starts from places you already use.

A few ideas that work well:

| Profile | What it does |
| --- | --- |
| `Photos → Backup HDD` | *Copy* your pictures to a USB disk. Nothing on the disk is ever deleted. |
| `Home → NAS` | *Mirror* your home folder to a server, with a *safety copy* and caches and trash left out |
| `NAS → Laptop` | Pull a shared folder from the server with *Update*, so newer local edits are kept |
| `Downloads → Archive` | *Move* finished downloads to a drive and free up the laptop |

#### Run a profile without opening the popup

Every profile can be started by name, from a keybinding, a script or a timer:

```sh
omarchy-shell io.github.arikisonfire.rsync.jobs run "Photos → Backup HDD"
omarchy-shell io.github.arikisonfire.rsync.jobs dryRun "Photos → Backup HDD"
omarchy-shell io.github.arikisonfire.rsync.jobs stop
omarchy-shell io.github.arikisonfire.rsync.jobs status      # idle | starting | running 42% | ok | failed | not started …
omarchy-shell io.github.arikisonfire.rsync.jobs show log    # job | options | filters | history | log
```

The run shows up in the bar icon, the log and the history like any other run.
Before it starts, the drive list is read again. If the disk is not plugged in or a
safety check fails, nothing runs: `status` says `not started`, and a notification
says why (unless notifications are turned off in the settings). Only one run at a
time: while one is on, the command says so and starts nothing.

> The command itself counts as the confirmation, so a profile that deletes (Mirror,
> Move) runs **without the second click**. Try it with `dryRun` first.

A keybinding, in `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + CTRL + R", "Sync photos", 'omarchy-shell io.github.arikisonfire.rsync.jobs run "Photos → Backup HDD"')
```

The same command works from a script or a timer (cron, or a systemd user timer). It
needs the Omarchy shell to be running, so a timer only fires while you are logged in.

### It knows your drives

![A drive is unplugged and plugged back in](docs/drive-reconnect.gif)

- A path on a removable drive is stored as the drive's **UUID plus a relative
  path**, so the job still works when the drive turns up at another mount point.
- **An empty source empties nothing.** A folder in `/mnt` whose drive isn't mounted
  is just an empty folder, and a Mirror from it would delete the whole backup. Such
  a run is refused; a dry run still shows what it would do.
- A missing drive is said so in red, and the run buttons stay disabled instead of
  quietly syncing into an empty folder.
- Source and destination fields offer recent locations, connected drives and the
  `Host` entries from your `~/.ssh/config`.

![A job whose drive is not connected](docs/job-disconnected.png)

### SSH without a terminal

![The password question in the popup](docs/log-ssh-running.png)

- Host keys, passwords, key passphrases and any other question ssh asks are
  answered **in the popup**. The popup never opens itself for a question, because
  that would take the keyboard focus away from whatever you are typing; you get a
  notification instead.
- **Remember in keyring** stores a password in the `login` keyring (libsecret), and
  only ever for the exact `user@host` that `ssh -G` resolved — never for a jump
  host. A password that stops working is removed again by itself.
- Key passphrases can be remembered too. They are checked against the key file
  before they are stored.
- **Test connection** and **Set up key login** (creates the key when missing, then
  runs `ssh-copy-id`) live next to the job.
- Port, identity file and extra ssh options are in Options › Connection.
  `ProxyJump` and everything else in your `~/.ssh/config` applies as usual.
- rsync daemon paths (`rsync://host/module`, `host::module`) work as well.

### A safety net for the dangerous flags

- A run that deletes on the destination is **refused** when the destination is `/`,
  `/run/media/<user>`, your home folder or any folder containing it, and anywhere
  inside a system tree (`/usr`, `/etc`, `/bin`, `/boot`, `/lib`, `/sbin`, `/dev`,
  `/proc`, `/sys`) — the remote side of an SSH job included, where you might be
  root. `/mnt`, `/srv`, `/opt`, `/media`, `/tmp` and `/var` are refused as such,
  but a folder inside them is exactly where a backup belongs and stays allowed.
  The same protection applies to the source of a Move.
- Right before such a run, local paths are resolved to the folders they really lead to
  and checked again, so a symlink can't smuggle the job into your home folder, and
  `Backup` and `backup` are known to be one folder on a FAT drive. Every mount point
  is checked too, network shares included: a run that would also empty what is
  mounted inside the destination is refused. That goes for `--force` as well, which
  clears a folder that is in the way of a file.
- What is mounted on a server can't be seen from here, nor what gets mounted while
  rsync is already running. The option *One file system* (`-x`) keeps rsync out of
  it, but then it also skips what is mounted inside the source.
- **What can't be checked doesn't run.** A deleting run needs the list of mounts and a
  source folder that can be read, and a job on a removable drive needs the list of
  drives. If one of them can't be had, nothing is started and the popup says why.
- Source and destination can't be the same folder, however the path is written, and a
  deleting run is refused when one lies inside the other in a way that would destroy
  files.
- Drives are remembered by their filesystem UUID, which can be cloned, so the
  drive's serial, size and file system are remembered with it. A drive that
  carries the UUID but not that identity is reported instead of quietly becoming
  the job's destination.
- With *Safe file names*, rsync can't judge the renamed files on the destination, so
  it is asked about them under their real names: a dry run in a temporary folder
  says which of them its `--delete` would remove, with all of your filters. What
  your filters keep stays, a safety copy is made where the job wants one, and
  everything counts against `--max-delete`. If part of the source can't be read,
  nothing is deleted at all, as rsync itself does it.
- Those deletions are reached through directory file descriptors opened with
  `O_NOFOLLOW`, from `/` down to the destination and below it. A destination swapped
  in the meantime and a symlinked folder inside it are reported and skipped instead
  of followed, and so is a drive that turns up inside the destination, even in the
  middle of a run: the kernel says for every folder that is opened which mount it is on.
- The temporary folder is filled the same way. The names in it come from the
  destination, so none of them is used as a path: each one is created in the open
  folder it belongs to, without following links. A name that would turn into `.` or
  `..` is not used at all. It stays on the destination, unopened, and the log names it.
- A deleting run needs a **second click** on *Confirm run* within four seconds.
  Editing the job cancels it.
- **Dry run** is always one click away and changes nothing.

### Safe file names on exFAT, FAT32 and NTFS

![Files with characters exFAT rejects](docs/log-safe-names.png)

Those file systems reject `\ : * ? " < > |` and names ending in a dot or a space,
and rsync stops with “Invalid argument”. With **Safe file names** those characters
are written as look-alikes (`：？＜＞＂＊｜＼`), copying back restores the originals,
and unchanged files are still skipped on the next run. Easy mode turns this on and
off for you; FAT32 destinations also get `--modify-window=1`, otherwise its 2-second
time stamps make every run copy everything again.

Two names such a drive can't tell apart (`a:b` next to `a：b`, `IMG_1.JPG` next to
`img_1.jpg`) are not written over each other: one is copied, the other is named in
the log, and the run reads *partly finished*. Every renamed file or folder takes an
rsync run of its own, so a thousand of them add about a minute. Options that change
where files go (`--relative`, `--files-from`, `--link-dest` and its relatives, batch
files) are refused in combination with safe file names.

### History and log

| History | Dry run |
| --- | --- |
| ![History](docs/history.png) | ![Dry run](docs/log-dry-run.png) |

- Every run is kept with its result, counts, transferred bytes, duration and the
  command line. **Run again**, **Load**, **Copy command** and **Remove** are one
  click away; a rerun asks for confirmation.
- Passwords in stored command lines and jobs are **redacted** (`sshpass -p`,
  `pass…=`, `scheme://user:pw@`).
- The log shows rsync's itemized changes live, filtered by New, Updated, Deleted,
  Attributes and Messages, with the current rate, the elapsed time and a Stop button.
- **Several monitors:** every bar shows the same run, history and profiles, and *Stop*
  works from each of them. A run belongs to the bar it was started from: if that
  monitor is disconnected, the run is cancelled and a notification says so.
- rsync exits 0 over a folder it could not remove because the filters keep
  something inside it. Those folders are **counted and named**, the run reads
  *partly finished* instead of a plain success, and the log says which filter
  rule would let them go.

### Bar icon

![The bar icon: SSH question, progress, done](docs/bar-icon.gif)

| The icon shows | Meaning |
| --- | --- |
| Faint ring | Idle |
| Ring filling up | A sync is running; the arc is the progress |
| Circling segment | rsync is still building the file list |
| Pulsing red padlock | ssh is waiting for an answer |
| Small `n` | A dry run is running |
| Check mark | The last run finished (six seconds) |
| Red dot | The last run failed |

A left-click opens the popup, a right-click during a run opens the Log tab, and the
tooltip carries the current percentage, rate and elapsed time.

### Notifications

![A notification when a run finishes](docs/notification.png)

Every finished run sends a notification, and so does a question from ssh while the
popup is closed. To start profiles from a keybinding or a timer, see
[Run a profile without opening the popup](#run-a-profile-without-opening-the-popup).

### Follows your theme

| Tokyo Night | Cirrus Day |
| --- | --- |
| ![Dark theme](docs/easy-mode.png) | ![Light theme](docs/light-theme.png) |

## How it was tested

Built and used on an Apple MacBook Air M2 (aarch64), currently with Omarchy 4.6.2,
rsync 3.5.2 and OpenSSH 10.6p2.

| Scenario | What was covered |
| --- | --- |
| Folder → folder on the laptop | Copy and Mirror, dry runs, filters, the delete guards |
| Laptop → USB hard disk (WD 2 TB, **exFAT**) | Mirror with `--delete`, safety copy, safe file names, drive recognised by UUID, unplugging and plugging back in |
| Linux server (StartOS) over SSH → the same USB disk | Password login answered in the popup, password remembered in the keyring, `Set up key login`, and a key with a passphrase kept in the keyring |
| exFAT and FAT32 images on a loop device | Edge cases of safe file names: look-alike collisions, names differing only in case, names that would become `.` or `..`, deletions with `--max-delete`, a symlinked folder on the destination, and on FAT32 paths typed in another case than on the drive |
| Random folders and options, over 5,000 jobs, a third of them on exFAT and FAT32 | Safe file names against plain rsync: same files, same deletions, same list of changes |
| The Omarchy shell in a private session | Two monitors, a locked keyring, wrong and saved passwords, key setup with a real `sshd`, unreadable settings files, a monitor unplugged during a run, and a Mirror onto a folder with something mounted in it while `findmnt` or `lsblk` fails, hangs or answers with half a list, or with the drive swapped between the click and the start |

The USB disk and the server were last used with 1.0.5. Safe file names were
rewritten for 1.0.6. That version and 1.0.7 ran on the images and in the private
session. The changes to them in 1.0.8 were tested in ordinary folders only, with
rsync 3.4.1, 3.5.0 and 3.5.2.

Automated tests, no shell needed:

```sh
node test-options.js        # 34 tests: option catalog, argv, safety guards, parsing, presets
node test-easy.js           #  9 tests: Easy mode questions, answers and summary
python3 test-safenames.py   # 66 tests: safe file names against a real rsync
```

**Not tested yet**, so reports are welcome: laptop-to-laptop over SSH, uploading to
a server, NTFS drives, rsync daemon (`rsync://`) targets, and x86_64
machines (nothing in the plugin is architecture specific).

## Requirements

| Needs | Comes with Omarchy |
| --- | --- |
| `rsync` 3.1 or newer (3.5 recommended; the option catalog covers current flags) | usually installed; otherwise install the `rsync` package |
| `ssh` from OpenSSH 8.4 or newer, only for server jobs | yes |
| `libsecret` (`secret-tool`) and a keyring such as gnome-keyring, only for *Remember in keyring* | yes |
| `python3`, `python-gobject` and an `xdg-desktop-portal`, for the folder picker and safe file names | yes |
| `wl-clipboard` for *Copy command*, `libnotify` for notifications, `util-linux` for `lsblk` and `findmnt` | yes |

The widget tells you when rsync is missing or too old, and the folder picker says
so when the portal is unavailable. Everything runs as your own user; the plugin
never needs root and never mounts drives itself.

## Install

```sh
omarchy plugin add https://github.com/arikisonfire/omarsync.git --enable
```

The icon appears in the right section of the bar.

## Update

Do this while no sync is running, because the update stops a running one.

```sh
omarchy plugin update io.github.arikisonfire.rsync
omarchy restart shell
```

The restart loads the new version. Without it, the running shell keeps the old one
until your next login.

## Remove

```sh
omarchy plugin remove io.github.arikisonfire.rsync
```

That leaves your jobs and history behind. To remove those as well:

```sh
rm -rf ~/.config/omarchy-rsync ~/.local/state/omarchy-rsync
secret-tool clear app omarchy-rsync
```

## Settings

In the Omarchy bar settings:

| Setting | Default | Meaning |
| --- | --- | --- |
| `notify` | `true` | Notify when a sync finishes or needs input |
| `defaultRsh` | `ssh` | The ssh command used for the SSH options, Test connection and key setup |
| `historyLimit` | `200` | Runs kept in history (10 to 1000) |

## Where your data lives

| What | Where |
| --- | --- |
| Jobs, profiles, Easy/Expert mode | `~/.config/omarchy-rsync/state.json` |
| Run history | `~/.local/state/omarchy-rsync/history.json` |
| Passwords and key passphrases | your `login` keyring, never a file of ours |
| SSH questions while a run is going on | FIFOs in a `0700` directory under `$XDG_RUNTIME_DIR` |

Both files are kept in `0700` directories and set to `0600`, because paths, host
names and profiles are private. One that can't be read is never written over: it is
kept as `<name>.unreadable-<time>`, and a notification says so.

Secrets travel over stdin and those FIFOs only, never in a command line, an
environment variable or a log. The control messages between ssh and the popup carry a
random token that is never exported, so no remote host can fake a question.

Command lines and jobs in the **history** are redacted, but a job you save as a
profile is stored as you typed it. If you put a password into Extra arguments, it
stays there in plain text — the keyring is the safe place for it, and the command
preview warns you.

The plugin talks to nothing but the rsync and ssh processes it starts.

## License

MIT. See [LICENSE](LICENSE).
