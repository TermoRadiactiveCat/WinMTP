```markdown
# winmtp

**Synchronous, thread-safe Python wrapper for Windows Portable Devices (MTP/WPD)**  
with support for **Windows 7 – Windows 11**.

`winmtp` provides two idiomatic entry points:

- **`MTPPath`** — a `pathlib`-compatible interface (`/`, `.exists()`, `.glob()`, `.read_bytes()`, etc.) for simple, readable code.
- **`MTPSession`** — a persistent WPD session for batch operations (bulk copying, building directory trees, recursive deletion) without the risk of crashing the MTP stack on Huawei/Xiaomi devices.

All COM calls are serialized into a dedicated background MTA thread with protection against USB disconnection hangs.

---

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [Basic Usage](#basic-usage)
  - [Listing Devices and Connecting](#listing-devices-and-connecting)
  - [Navigating the Device (`MTPPath`)](#navigating-the-device-mtppath)
  - [Reading Metadata](#reading-metadata)
  - [Downloading and Uploading Files](#downloading-and-uploading-files)
  - [Progress and Cancellation](#progress-and-cancellation)
  - [Working with Folders](#working-with-folders)
  - [Searching Files (glob / rglob / walk)](#searching-files-glob--rglob--walk)
  - [In-Memory Read and Write](#in-memory-read-and-write)
- [Persistent Sessions (`MTPSession`)](#persistent-sessions-mtpsession)
- [Error Handling](#error-handling)
- [Multithreading](#multithreading)
- [Recovery from Hangs](#recovery-from-hangs)
- [API Reference (Summary)](#api-reference-summary)
- [FAQ / Troubleshooting](#faq--troubleshooting)
- [License](#license)

---

## Features

| | |
|---|---|
| 🗂 **`pathlib`-compatible API** | `MTPPath` supports `/`, `.parent`, `.name`, `.suffix`, `.exists()`, `.stat()`, `.iterdir()`, `.glob()`, `.rglob()`, `.walk()`, `.read_text()`, `.write_bytes()` — familiar syntax. |
| 🔒 **Thread Safety** | Safe to call from any thread (`threading.Thread`, `QThread` in PySide/PyQt, `ThreadPoolExecutor`). COM calls are marshalled into a single MTA thread. |
| ⚡ **Persistent Sessions** | `device.session()` keeps a WPD session open for a batch of operations — faster and more stable on Huawei/Xiaomi. |
| 📡 **Streaming with Progress** | Chunked `IStream` with `on_progress(current, total)` and `cancel_check()` callbacks. |
| 🛟 **Hang Protection** | Timeouts on every COM call, automatic thread pool recreation, `winmtp.reset_com()` for `WM_DEVICECHANGE`. |
| 🪶 **Minimal Dependencies** | Only `comtypes`. Python **3.8+**. |

---

## Requirements

- **OS:** Windows 7 / 8 / 8.1 / 10 / 11
- **Python:** 3.8+
- **Dependencies:** `comtypes>=1.1.14`

> ⚠️ On **Windows N** editions and **Windows Server**, `PortableDeviceApi.dll` may be missing.  
> Install the *Media Feature Pack* from Microsoft, otherwise `winmtp.is_available()` will return `False`.

---

## Installation

From GitHub (latest version):

```bash
pip install git+https://github.com/TermoRadiactiveCat/python-winmtp.git
```

From a local clone:

```bash
git clone https://github.com/TermoRadiactiveCat/python-winmtp.git
cd winmtp
pip install .
```

---

## Quick Start

Copy all photos from `DCIM/Camera` to your computer — in three lines:

```python
import winmtp

device = winmtp.connect(0)                        # first MTP device
camera = device.storages()[0] / "DCIM" / "Camera" # MTPPath

for photo in camera.glob("*.jpg"):
    photo.download_to("C:/backup/")
```

Upload a local file to the phone:

```python
import winmtp

device = winmtp.connect(0)
target = device.storages()[0] / "Download"
target.upload_from("C:/music/song.mp3")
```

---

## Basic Usage

### Listing Devices and Connecting

```python
import winmtp

# Check whether WPD is available on this system
if not winmtp.is_available():
    raise RuntimeError("WPD is not available on this system")

# List connected devices
for dev in winmtp.list_devices():
    print(f"{dev.name}  "
          f"{dev.free_bytes / 1e9:.1f} / {dev.total_bytes / 1e9:.1f} GB")

# Connect by index
device = winmtp.connect(0)

# By name (case-insensitive, partial match supported)
device = winmtp.connect("Pixel 7")
device = winmtp.connect("pixel")           # also works

# By full device_id (e.g. from the device list)
device = winmtp.connect(r"\\?\usb#vid_18d1&pid_4ee1#...#{6ac27878-...}")
```

`MTPDevice` methods:

```python
device.is_connected()          # True / False
device.is_locked()             # True if the screen is locked / "Charging only" mode
device.refresh_storage_info()  # → (total_bytes, free_bytes)
device.storages()              # → [MTPPath("mtp://Pixel 7/Internal shared storage"), ...]
```

---

### Navigating the Device (`MTPPath`)

`MTPPath` behaves like `pathlib.Path`, but is bound to an MTP device. It can be created in three ways:

```python
from winmtp import MTPPath

# 1. Via the device (recommended)
device = winmtp.connect(0)
root  = device.root                       # MTPPath("mtp://Pixel 7")
dcim  = root / "Internal shared storage" / "DCIM"
pics  = dcim / "Camera"

# 2. From a URI string (lazy — WPD is queried only when accessed)
pics = MTPPath("mtp://Pixel 7/Internal shared storage/DCIM/Camera")

# 3. With explicit existence check and ObjectID resolution
pics = MTPPath.from_uri("mtp://Pixel 7/DCIM/Camera", resolve=True)
```

Standard operations:

```python
pics.name              # 'Camera'
pics.stem              # 'Camera'
pics.suffix            # '' (for a file 'photo.jpg' → '.jpg')
pics.suffixes          # [] (for 'photo.tar.gz' → ['.tar', '.gz'])
pics.parent            # MTPPath("mtp://Pixel 7/Internal shared storage/DCIM")
pics.parents           # list of all parents up to the root
pics.with_name("Photos")
pics.with_suffix(".png")

# Checks
pics.exists()          # True
pics.is_dir()          # True
pics.is_file()         # False

# Metadata (like os.stat_result)
st = pics.stat()
print(st.st_size, st.st_mtime, st.st_ctime, st.st_mode)

# Explicit resolution of ObjectID and metadata
pics.resolve()

# Get the MTPDevice instance that owns this path
pics.device
```

For `pathlib` compatibility there is `winmtp.is_mtp_path(obj)`:

```python
winmtp.is_mtp_path(pics)                          # True
winmtp.is_mtp_path("mtp://Pixel 7/DCIM")          # True
winmtp.is_mtp_path("C:/Users/me/photo.jpg")       # False
```

---

### Reading Metadata

```python
for entry in pics.iterdir():
    kind = "DIR " if entry.is_dir() else "FILE"
    print(f"{kind} {entry.name}")
```

> `iterdir()` performs **one WPD call** per folder. `entry.is_dir()` uses cached metadata — no additional device access.

---

### Downloading and Uploading Files

**Downloading** a single file:

```python
photo = pics / "IMG_0001.jpg"

# Into an existing folder (name is preserved)
local = photo.download_to("C:/backup/")             # → Path("C:/backup/IMG_0001.jpg")

# Into a specific file
photo.download_to("C:/backup/renamed.jpg")

# Do not overwrite existing files
photo.download_to("C:/backup/", overwrite=False)    # raises FileExistsError
```

**Uploading** a single file:

```python
target_dir = device.storages()[0] / "Download"

# Keeping the local file name
new_path = target_dir.upload_from("C:/music/song.mp3")
print(new_path)                                     # MTPPath("mtp://Pixel 7/.../song.mp3")

# Renaming on upload
target_dir.upload_from("C:/music/song.mp3", name="track01.mp3")

# Without overwriting
target_dir.upload_from("C:/music/song.mp3", overwrite=False)
```

`download_to` / `upload_from` return `Path` / `MTPPath` respectively.

---

### Progress and Cancellation

Both transfer operations accept callbacks:

```python
def on_progress(current: int, total: int) -> None:
    pct = (current / total * 100) if total else 0
    print(f"\r{pct:5.1f}%  {current / 1e6:.1f} / {total / 1e6:.1f} MB", end="")

cancelled = False
def should_cancel() -> bool:
    return cancelled   # return True to abort with MTPCancelledError

pics.joinpath("IMG_0001.jpg").download_to(
    "C:/backup/",
    on_progress=on_progress,
    cancel_check=should_cancel,
)
```

Cancellation raises `MTPCancelledError`, and the partially downloaded local file is deleted automatically.

> `MTPPath` has no `joinpath`; use the `/` operator instead:
> ```python
> (pics / "IMG_0001.jpg").download_to("C:/backup/")
> ```

---

### Working with Folders

**Creating:**

```python
backup = device.storages()[0] / "Backup" / "2024" / "Photos"

backup.mkdir(parents=True, exist_ok=True)   # creates the whole chain
backup.mkdir()                              # creates only the last component if the parent exists
```

**Renaming:**

```python
new_path = backup.rename("Photos_2024")
print(new_path)   # MTPPath with the updated name
```

**Deleting a file:**

```python
(backup / "old.txt").unlink()
(backup / "old.txt").unlink(missing_ok=True)   # do not raise if the file does not exist
```

**Deleting a folder:**

```python
backup.rmdir()                     # only if empty → otherwise OSError

backup.rmdir(recursive=True)       # recursively, bottom-up, in a single WPD session
backup.rmdir(
    recursive=True,
    on_progress=lambda name, done, total: print(f"{done}/{total} {name}"),
    cancel_check=lambda: False,
)
```

> ⚠️ You **cannot** create/delete/rename objects in the **`DEVICE` root** (for example, the storages themselves such as `Internal shared storage`). WPD does not support this — the library will raise `ValueError`.

---

### Searching Files (glob / rglob / walk)

```python
# In the current folder
for photo in pics.glob("*.jpg"):
    print(photo.name)

# Recursively (equivalent to pics.rglob("*.jpg"))
for photo in pics.glob("**/*.jpg"):
    print(photo)

# Direct rglob
for video in pics.rglob("*.mp4"):
    ...

# Directory tree traversal, like Path.walk() in Python 3.12
for root_dir, dirs, files in pics.walk():
    print(f"{root_dir}  ({len(dirs)} dirs, {len(files)} files)")
    for d in dirs:
        print(f"  [D] {d.name}")
    for f in files:
        print(f"  [F] {f.name}")
```

`walk()` yields `(dirpath, dirnames_paths, filenames_paths)`, where all elements are `MTPPath`.

---

### In-Memory Read and Write

Useful for small text files (configs, JSON, logs):

```python
config = device.storages()[0] / "config.json"

# Write (overwrites the file if it exists)
config.write_text('{"theme": "dark"}', encoding="utf-8")
config.write_bytes(b"\x00\x01\x02")

# Read
text  = config.read_text(encoding="utf-8")
data  = config.read_bytes()
```

> Under the hood this uses a temporary file + `upload_from`/`download_to`. For large volumes (tens/hundreds of MB), prefer explicit `download_to` / `upload_from` with progress callbacks.

---

## Persistent Sessions (`MTPSession`)

Every `MTPPath.*` call opens and closes the WPD device from scratch. For **bulk operations** this is slow and unstable (especially on Huawei/Xiaomi — the device may crash after 50+ consecutive reconnects).

`MTPSession` keeps **one** WPD session open for the entire batch:

```python
import winmtp
from pathlib import Path

device = winmtp.connect(0)

with device.session() as s:
    # Build a directory tree in a single pass
    s.mkdir("Internal shared storage/Backup/2024/Photos", parents=True, exist_ok=True)

    # Upload all local files
    local_dir = Path("C:/photos")
    for f in local_dir.iterdir():
        if f.is_file():
            s.upload(
                f,
                f"Internal shared storage/Backup/2024/Photos/{f.name}",
                overwrite=True,
                on_progress=lambda c, t: print(f"{f.name}: {c}/{t}"),
            )

    # Download a specific file back
    s.download(
        "Internal shared storage/Backup/2024/Photos/cat.jpg",
        "C:/restored/cat.jpg",
    )

    # Rename and delete
    s.rename("Internal shared storage/Backup/2024", "Backup_2024")
    s.remove("Internal shared storage/OldStuff", recursive=True)
```

`MTPSession` methods:

| Method | Description |
|---|---|
| `listdir(path)` | folder contents → `List[MTPItem]` |
| `mkdir(path, parents=False, exist_ok=False)` | create a folder (returns `object_id`) |
| `upload(local, remote, overwrite=True, on_progress=None, cancel_check=None)` | upload a file |
| `download(remote, local, overwrite=True, on_progress=None, cancel_check=None)` | download a file (returns `Path`) |
| `download_folder(remote, local, overwrite=True, on_progress=None, cancel_check=None)` | recursively download a folder (returns `Path`) |
| `upload_folder(local, remote, overwrite=True, on_progress=None, cancel_check=None)` | recursively upload a folder (returns `MTPPath`) |
| `remove(path, recursive=False, on_progress=None, cancel_check=None)` | delete a file/folder |
| `rename(path, new_name)` | rename |

Paths in `MTPSession` can be passed either as a string (`"Internal shared storage/Backup/file.txt"`) or as an `MTPPath` object.

**Tip:** open with `read_only=True` if the session is only used for reading — this reduces the risk of accidental writes.

```python
with device.session(read_only=True) as s:
    for item in s.listdir("Internal shared storage/DCIM"):
        print(item.name)
```

### Recursive Folder Transfer

`download_folder` and `upload_folder` recursively traverse an entire directory tree using only the existing `listdir`/`mkdir`/`download`/`upload` primitives. They do not delete anything on the device, and they propagate `on_progress` and `cancel_check` to every file transfer.

**Download a folder from the device to your computer:**

```python
with device.session() as s:
    s.download_folder(
        "Internal shared storage/DCIM/Camera",
        "C:/backup/Camera",
        overwrite=True,
        on_progress=lambda c, t: print(f"\r{c}/{t}", end=""),
    )
```

**Upload a local folder to the device:**

```python
with device.session() as s:
    s.upload_folder(
        "C:/backup/Camera",
        "Internal shared storage/DCIM/Camera_Restored",
        overwrite=True,
    )
```

Notes:

- `download_folder` creates `local_path` if it does not exist, then mirrors the remote tree into it. Subdirectories are created via `Path.mkdir(parents=True, exist_ok=True)`; files are transferred through `session.download()`.
- `upload_folder` calls `session.mkdir(remote_path, parents=True, exist_ok=True)` and then walks the local directory recursively, calling `session.upload()` for each file. Local directories are mirrored as remote directories.
- Both methods raise `NotADirectoryError` (upload) or any `MTPError` raised by the underlying file operation. There is no rollback — partially transferred trees remain on disk/device.
- Direct folder move **within a single MTP device** is not supported (the MTP protocol has no `MoveObject`, and `winmtp` does not emulate it). If you need that, emulate it via `download_folder` → `upload_folder` → `remove(recursive=True)` using a temporary local directory.

---

## Error Handling

All exceptions inherit from `MTPError` (which is itself an `OSError`), so they are compatible with code expecting standard `FileNotFoundError`, `PermissionError`, `TimeoutError`.

```python
import winmtp
from winmtp import (
    MTPError,
    WPDNotAvailableError,
    MTPDeviceNotFoundError,
    MTPPathNotFoundError,
    MTPFileExistsError,
    MTPDeviceLockedError,
    MTPPermissionError,
    MTPTimeoutError,
    MTPCancelledError,
)

try:
    device = winmtp.connect("Pixel 7")
    dcim = device.storages()[0] / "DCIM"
    dcim.glob("*.jpg")
except MTPDeviceLockedError:
    print("Unlock the screen and select 'File Transfer (MTP)'")
except MTPDeviceNotFoundError:
    print("Device is not connected")
except MTPPathNotFoundError as e:
    print(f"Path not found: {e}")
except MTPTimeoutError:
    print("Device is not responding — try winmtp.reset_com()")
except MTPCancelledError:
    print("Operation cancelled by the user")
except MTPError as e:
    print(f"MTP error: {e}  (HRESULT: {e.hresult})")
```

Hierarchy:

```
MTPError (OSError)
├── WPDNotAvailableError
├── MTPDeviceNotFoundError
├── MTPPathNotFoundError     (also FileNotFoundError)
├── MTPFileExistsError       (also FileExistsError)
├── MTPDeviceLockedError     (also PermissionError)
├── MTPPermissionError       (also PermissionError)
├── MTPTimeoutError          (also TimeoutError)
└── MTPCancelledError
```

---

## Multithreading

The library is thread-safe: all COM calls are marshalled into a dedicated MTA thread, and public methods are guarded by a mutex. Example with `ThreadPoolExecutor`:

```python
from concurrent.futures import ThreadPoolExecutor
import winmtp

device = winmtp.connect(0)
pics = device.storages()[0] / "DCIM" / "Camera"

def download_one(p):
    p.download_to("C:/backup/")

with ThreadPoolExecutor(max_workers=4) as pool:
    pool.map(download_one, pics.glob("*.jpg"))
```

Example with Qt (`QThread`):

```python
from PySide6.QtCore import QThread, Signal

class Downloader(QThread):
    done = Signal(str)

    def run(self):
        device = winmtp.connect(0)
        for photo in (device.storages()[0] / "DCIM" / "Camera").glob("*.jpg"):
            photo.download_to("C:/backup/")
            self.done.emit(photo.name)
```

> Thread safety does not mean parallel transfers over USB — that is physically impossible. It means proper serialization of calls: multiple threads may **invoke** operations concurrently, but they will execute one after another.

---

## Recovery from Hangs

If the USB cable is unplugged during an operation, the MTP stack may hang. The library detects this via timeout (typically 20–60 s) and raises `MTPTimeoutError`.

For immediate recovery (e.g. in a `WM_DEVICECHANGE` handler):

```python
import winmtp

# When a USB device is disconnected
def on_device_change():
    winmtp.reset_com()
```

Or through `MTPDevice`:

```python
device = winmtp.connect(0)
device.reset_com()
```

After `reset_com()`, the next call will automatically recreate the COM thread. **Default behavior:** after a hang, the library rejects new calls for 2 minutes with `MTPTimeoutError` to avoid getting stuck in a queue. `reset_com()` clears this cooldown.

---

## API Reference (Summary)

### Top-Level Functions (`winmtp.*`)

| Function | Description |
|---|---|
| `is_available() -> bool` | Whether WPD is available on this system (initializes the COM thread) |
| `list_devices() -> List[MTPDevice]` | All connected devices |
| `connect(target=0) -> MTPDevice` | `int` (index), `str` (name or `device_id`) |
| `reset_com() -> None` | Recreate the COM thread |
| `is_mtp_path(obj) -> bool` | Check whether an object/string is an MTP path |

### `MTPDevice`

| Member | Description |
|---|---|
| `device_id`, `name` | Identifier and friendly name |
| `total_bytes`, `free_bytes` | Total and free capacity (refreshed via `refresh_storage_info()`) |
| `root` | `MTPPath("mtp://<name>")` |
| `storages()` | List of storages (`MTPPath`) |
| `is_connected()` | Whether the device is connected |
| `is_locked()` | Whether the screen is locked / "Charging only" mode |
| `refresh_storage_info() -> (total, free)` | Re-query capacities |
| `session(read_only=False)` | Open an `MTPSession` |
| `MTPDevice.list_all(use_cache=False)` | All devices (cache TTL = 1.5 s) |
| `reset_com()` | Static method, see above |

### `MTPPath`

| Category | Methods |
|---|---|
| **Navigation** | `name`, `stem`, `suffix`, `suffixes`, `parent`, `parents`, `with_name()`, `with_suffix()`, `/` |
| **Checks** | `exists()`, `is_dir()`, `is_file()`, `is_symlink()` (always `False`), `stat()`, `resolve()` |
| **Traversal** | `iterdir()`, `glob(pattern)`, `rglob(pattern)`, `walk()` |
| **Modification** | `mkdir()`, `rename()`, `unlink()`, `rmdir()` |
| **Transfer** | `download_to()`, `upload_from()` |
| **Data** | `read_bytes()`, `read_text()`, `write_bytes()`, `write_text()` |
| **Other** | `to_uri()`, `from_uri()`, `.device` |

### `MTPSession`

| Method | Returns |
|---|---|
| `listdir(path)` | `List[MTPItem]` |
| `mkdir(path, parents, exist_ok)` | `str` (object_id) |
| `upload(local, remote, ...)` | `None` |
| `download(remote, local, ...)` | `Path` |
| `download_folder(remote, local, ...)` | `Path` |
| `upload_folder(local, remote, ...)` | `MTPPath` |
| `remove(path, recursive, ...)` | `None` |
| `rename(path, new_name)` | `None` |

---

## FAQ / Troubleshooting

### `WPDNotAvailableError` on startup

Windows N/Server does not include `PortableDeviceApi.dll`. Install the **Media Feature Pack**.

### `MTPDeviceNotFoundError`

- The device is not connected, or it is in "Charging only" mode. On Android, pull down the notification shade → "USB" → "File Transfer (MTP)".
- The device is locked. Unlock it and try again.

### `MTPDeviceLockedError` on `device.storages()`

Same as above: unlock the screen and select "File Transfer (MTP)".

### The device crashes when processing many files

Use `device.session()` — it significantly reduces load on the MTP stack (especially on Huawei and Xiaomi).

### `MTPTimeoutError` during copying

Large files are streamed without a timeout. If the error occurred, the device has probably hung. Try:

```python
winmtp.reset_com()
device = winmtp.connect(0)  # reconnect
```

### Transfer of many small files is too slow

This is a limitation of the MTP protocol. You can speed it up with `device.session()`, but it will not get dramatically faster — every file is a separate USB transaction.

### `MTPFileExistsError` on upload

Either pass `overwrite=True` (the default), or check for existence via `(target_dir / name).exists()`.

---

## License

**MIT**. See `LICENSE` in the repository.

---

<p align="center">
  <sub>Made by <a href="https://github.com/TermoRadiactiveCat">TermoRadiactiveCat</a> · Windows 7–11 · Python 3.8+</sub>
</p>
```