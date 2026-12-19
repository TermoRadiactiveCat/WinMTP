# winmtp

**Синхронная, потокобезопасная Python-обёртка для работы с Windows Portable Devices (MTP/WPD)**  
с поддержкой **Windows 7 – Windows 11**.

`winmtp` даёт две идиоматичные точки входа:

- **`MTPPath`** — `pathlib`-совместимый интерфейс (`/`, `.exists()`, `.glob()`, `.read_bytes()` и т.д.) для простого и читаемого кода.
- **`MTPSession`** — постоянная WPD-сессия для пакетных операций (массовое копирование, создание дерева папок, рекурсивное удаление) без риска «уронить» MTP-стек на Huawei/Xiaomi.

Все вызовы COM сериализуются в выделенный фоновый MTA-поток с защитой от зависаний при обрыве USB.

---

## Содержание

- [Возможности](#возможности)
- [Требования](#требования)
- [Установка](#установка)
- [Быстрый старт](#быстрый-старт)
- [Основное использование](#основное-использование)
  - [Список устройств и подключение](#список-устройств-и-подключение)
  - [Навигация по устройству (`MTPPath`)](#навигация-по-устройству-mtppath)
  - [Чтение метаданных](#чтение-метаданных)
  - [Скачивание и загрузка файлов](#скачивание-и-загрузка-файлов)
  - [Прогресс и отмена](#прогресс-и-отмена)
  - [Работа с папками](#работа-с-папками)
  - [Поиск файлов (glob / rglob / walk)](#поиск-файлов-glob--rglob--walk)
  - [Чтение и запись «в памяти»](#чтение-и-запись-в-памяти)
- [Постоянные сессии (`MTPSession`)](#постоянные-сессии-mtpsession)
- [Обработка ошибок](#обработка-ошибок)
- [Многопоточность](#многопоточность)
- [Восстановление после зависаний](#восстановление-после-зависаний)
- [Справочник API (краткий)](#справочник-api-краткий)
- [FAQ / Troubleshooting](#faq--troubleshooting)
- [Лицензия](#лицензия)

---

## Возможности

| | |
|---|---|
| 🗂 **`pathlib`-совместимый API** | `MTPPath` поддерживает `/`, `.parent`, `.name`, `.suffix`, `.exists()`, `.stat()`, `.iterdir()`, `.glob()`, `.rglob()`, `.walk()`, `.read_text()`, `.write_bytes()` — знакомый синтаксис. |
| 🔒 **Потокобезопасность** | Безопасно вызывать из любого потока (`threading.Thread`, `QThread` в PySide/PyQt, `ThreadPoolExecutor`). COM-вызовы проксируются в единый MTA-поток. |
| ⚡ **Постоянные сессии** | `device.session()` держит WPD-сессию открытой для пачки операций — быстрее и стабильнее на Huawei/Xiaomi. |
| 📡 **Потоковая передача с прогрессом** | Chunked `IStream` с колбэками `on_progress(current, total)` и `cancel_check()`. |
| 🛟 **Защита от зависаний** | Таймауты на все COM-вызовы, автопересоздание пула потоков, `winmtp.reset_com()` для `WM_DEVICECHANGE`. |
| 🪶 **Минимум зависимостей** | Только `comtypes`. Python **3.8+**. |

---

## Требования

- **ОС:** Windows 7 / 8 / 8.1 / 10 / 11
- **Python:** 3.8+
- **Зависимости:** `comtypes>=1.1.14`

> ⚠️ На редакциях **Windows N** и **Windows Server** может отсутствовать `PortableDeviceApi.dll`.  
> Установите *Media Feature Pack* от Microsoft, иначе `winmtp.is_available()` вернёт `False`.

---

## Установка

Из GitHub (актуальная версия):

```bash
pip install git+https://github.com/TermoRadiactiveCat/winmtp.git
```

Из локального клона:

```bash
git clone https://github.com/TermoRadiactiveCat/winmtp.git
cd winmtp
pip install .
```

---

## Быстрый старт

Скопировать все фотографии из `DCIM/Camera` на компьютер — три строки:

```python
import winmtp

device = winmtp.connect(0)                        # первое MTP-устройство
camera = device.storages()[0] / "DCIM" / "Camera" # MTPPath

for photo in camera.glob("*.jpg"):
    photo.download_to("C:/backup/")
```

Загрузить локальный файл на телефон:

```python
import winmtp

device = winmtp.connect(0)
target = device.storages()[0] / "Download"
target.upload_from("C:/music/song.mp3")
```

---

## Основное использование

### Список устройств и подключение

```python
import winmtp

# Проверка доступности WPD в системе
if not winmtp.is_available():
    raise RuntimeError("WPD недоступен на этой системе")

# Список подключённых устройств
for dev in winmtp.list_devices():
    print(f"{dev.name}  "
          f"{dev.free_bytes / 1e9:.1f} / {dev.total_bytes / 1e9:.1f} GB")

# Подключение по индексу
device = winmtp.connect(0)

# По имени (без учёта регистра, поддерживается частичное совпадение)
device = winmtp.connect("Pixel 7")
device = winmtp.connect("pixel")           # тоже сработает

# По полному device_id (например, из списка устройств)
device = winmtp.connect(r"\\?\usb#vid_18d1&pid_4ee1#...#{6ac27878-...}")
```

Методы `MTPDevice`:

```python
device.is_connected()          # True / False
device.is_locked()             # True, если экран заблокирован / режим "Только зарядка"
device.refresh_storage_info()  # → (total_bytes, free_bytes)
device.storages()              # → [MTPPath("mtp://Pixel 7/Internal shared storage"), ...]
```

---

### Навигация по устройству (`MTPPath`)

`MTPPath` ведёт себя как `pathlib.Path`, но привязан к MTP-устройству. Создаётся тремя способами:

```python
from winmtp import MTPPath

# 1. Через устройство (рекомендуется)
device = winmtp.connect(0)
root  = device.root                       # MTPPath("mtp://Pixel 7")
dcim  = root / "Internal shared storage" / "DCIM"
pics  = dcim / "Camera"

# 2. Из URI-строки (лениво — WPD опрашивается только при обращении)
pics = MTPPath("mtp://Pixel 7/Internal shared storage/DCIM/Camera")

# 3. С явной проверкой существования и разрешением ObjectID
pics = MTPPath.from_uri("mtp://Pixel 7/DCIM/Camera", resolve=True)
```

Стандартные операции:

```python
pics.name              # 'Camera'
pics.stem              # 'Camera'
pics.suffix            # '' (для файла 'photo.jpg' → '.jpg')
pics.suffixes          # [] (для 'photo.tar.gz' → ['.tar', '.gz'])
pics.parent            # MTPPath("mtp://Pixel 7/Internal shared storage/DCIM")
pics.parents           # список всех родителей до корня
pics.with_name("Photos")
pics.with_suffix(".png")

# Проверки
pics.exists()          # True
pics.is_dir()          # True
pics.is_file()         # False

# Метаданные (аналог os.stat_result)
st = pics.stat()
print(st.st_size, st.st_mtime, st.st_ctime, st.st_mode)

# Явное разрешение ObjectID и метаданных
pics.resolve()

# Получить экземпляр MTPDevice, которому принадлежит путь
pics.device
```

Для совместимости с `pathlib` есть `winmtp.is_mtp_path(obj)`:

```python
winmtp.is_mtp_path(pics)                          # True
winmtp.is_mtp_path("mtp://Pixel 7/DCIM")          # True
winmtp.is_mtp_path("C:/Users/me/photo.jpg")       # False
```

---

### Чтение метаданных

```python
for entry in pics.iterdir():
    kind = "DIR " if entry.is_dir() else "FILE"
    print(f"{kind} {entry.name}")
```

> `iterdir()` выполняет **один WPD-вызов** на папку. `entry.is_dir()` использует закэшированные метаданные, дополнительного обращения к устройству нет.

---

### Скачивание и загрузка файлов

**Скачивание** одного файла:

```python
photo = pics / "IMG_0001.jpg"

# В существующую папку (имя сохраняется)
local = photo.download_to("C:/backup/")             # → Path("C:/backup/IMG_0001.jpg")

# В конкретный файл
photo.download_to("C:/backup/renamed.jpg")

# Не перезаписывать существующие
photo.download_to("C:/backup/", overwrite=False)    # бросит FileExistsError
```

**Загрузка** одного файла:

```python
target_dir = device.storages()[0] / "Download"

# С сохранением локального имени
new_path = target_dir.upload_from("C:/music/song.mp3")
print(new_path)                                     # MTPPath("mtp://Pixel 7/.../song.mp3")

# С переименованием
target_dir.upload_from("C:/music/song.mp3", name="track01.mp3")

# Без перезаписи
target_dir.upload_from("C:/music/song.mp3", overwrite=False)
```

`download_to` / `upload_from` возвращают `Path` / `MTPPath` соответственно.

---

### Прогресс и отмена

Обе операции передачи принимают колбэки:

```python
def on_progress(current: int, total: int) -> None:
    pct = (current / total * 100) if total else 0
    print(f"\r{pct:5.1f}%  {current / 1e6:.1f} / {total / 1e6:.1f} MB", end="")

cancelled = False
def should_cancel() -> bool:
    return cancelled   # верните True — передача прервётся с MTPCancelledError

pics.joinpath("IMG_0001.jpg").download_to(
    "C:/backup/",
    on_progress=on_progress,
    cancel_check=should_cancel,
)
```

Отмена возбуждает `MTPCancelledError`, а недокачанный локальный файл удаляется автоматически.

> В `MTPPath` нет `joinpath`, используйте оператор `/`:
> ```python
> (pics / "IMG_0001.jpg").download_to("C:/backup/")
> ```

---

### Работа с папками

**Создание:**

```python
backup = device.storages()[0] / "Backup" / "2024" / "Photos"

backup.mkdir(parents=True, exist_ok=True)   # создаст всю цепочку
backup.mkdir()                              # только последнюю, если родитель существует
```

**Переименование:**

```python
new_path = backup.rename("Photos_2024")
print(new_path)   # MTPPath с обновлённым именем
```

**Удаление файла:**

```python
(backup / "old.txt").unlink()
(backup / "old.txt").unlink(missing_ok=True)   # не бросать, если файла нет
```

**Удаление папки:**

```python
backup.rmdir()                     # только если пустая → иначе OSError

backup.rmdir(recursive=True)       # рекурсивно, снизу вверх в одной WPD-сессии
backup.rmdir(
    recursive=True,
    on_progress=lambda name, done, total: print(f"{done}/{total} {name}"),
    cancel_check=lambda: False,
)
```

> ⚠️ **Нельзя** создавать/удалять/переименовывать объекты **в корне `DEVICE`** (например, сами хранилища `Internal shared storage`). WPD это не поддерживает — библиотека бросит `ValueError`.

---

### Поиск файлов (glob / rglob / walk)

```python
# В текущей папке
for photo in pics.glob("*.jpg"):
    print(photo.name)

# Рекурсивно (эквивалент pics.rglob("*.jpg"))
for photo in pics.glob("**/*.jpg"):
    print(photo)

# Прямой rglob
for video in pics.rglob("*.mp4"):
    ...

# Обход дерева как в Python 3.12 Path.walk()
for root_dir, dirs, files in pics.walk():
    print(f"{root_dir}  ({len(dirs)} dirs, {len(files)} files)")
    for d in dirs:
        print(f"  [D] {d.name}")
    for f in files:
        print(f"  [F] {f.name}")
```

`walk()` отдаёт `(dirpath, dirnames_paths, filenames_paths)`, где все элементы — `MTPPath`.

---

### Чтение и запись «в памяти»

Удобно для маленьких текстовых файлов (конфиги, JSON, логи):

```python
config = device.storages()[0] / "config.json"

# Запись (перезаписывает файл, если он существует)
config.write_text('{"theme": "dark"}', encoding="utf-8")
config.write_bytes(b"\x00\x01\x02")

# Чтение
text  = config.read_text(encoding="utf-8")
data  = config.read_bytes()
```

> Под капотом используется временный файл + `upload_from`/`download_to`. Для больших объёмов (десятки/сотни МБ) предпочтительнее явные `download_to` / `upload_from` с прогрессом.

---

## Постоянные сессии (`MTPSession`)

Каждый вызов `MTPPath.*` открывает и закрывает WPD-устройство заново. Для **массовых операций** это медленно и нестабильно (особенно на Huawei/Xiaomi — устройство может «упасть» после 50+ реконнектов подряд).

`MTPSession` держит **одну** WPD-сессию на всю пачку операций:

```python
import winmtp
from pathlib import Path

device = winmtp.connect(0)

with device.session() as s:
    # Создаём дерево папок за один проход
    s.mkdir("Internal shared storage/Backup/2024/Photos", parents=True, exist_ok=True)

    # Заливаем все локальные файлы
    local_dir = Path("C:/photos")
    for f in local_dir.iterdir():
        if f.is_file():
            s.upload(
                f,
                f"Internal shared storage/Backup/2024/Photos/{f.name}",
                overwrite=True,
                on_progress=lambda c, t: print(f"{f.name}: {c}/{t}"),
            )

    # Скачиваем обратно конкретный файл
    s.download(
        "Internal shared storage/Backup/2024/Photos/cat.jpg",
        "C:/restored/cat.jpg",
    )

    # Переименовываем и удаляем
    s.rename("Internal shared storage/Backup/2024", "Backup_2024")
    s.remove("Internal shared storage/OldStuff", recursive=True)
```

Методы `MTPSession`:

| Метод | Что делает |
|---|---|
| `listdir(path)` | содержимое папки → `List[MTPItem]` |
| `mkdir(path, parents=False, exist_ok=False)` | создать папку (возвращает `object_id`) |
| `upload(local, remote, overwrite=True, on_progress=None, cancel_check=None)` | залить файл |
| `download(remote, local, overwrite=True, on_progress=None, cancel_check=None)` | скачать файл (возвращает `Path`) |
| `remove(path, recursive=False, on_progress=None, cancel_check=None)` | удалить файл/папку |
| `rename(path, new_name)` | переименовать |

Пути в `MTPSession` можно передавать как строкой (`"Internal shared storage/Backup/file.txt"`), так и объектом `MTPPath`.

**Совет:** открывайте `read_only=True`, если сессия нужна только для чтения — это снижает риск случайной записи.

```python
with device.session(read_only=True) as s:
    for item in s.listdir("Internal shared storage/DCIM"):
        print(item.name)
```

---

## Обработка ошибок

Все исключения наследуются от `MTPError` (который сам по себе — `OSError`), поэтому совместимы с кодом, ожидающим стандартные `FileNotFoundError`, `PermissionError`, `TimeoutError`.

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
    print("Разблокируйте экран и выберите 'Передача файлов (MTP)'")
except MTPDeviceNotFoundError:
    print("Устройство не подключено")
except MTPPathNotFoundError as e:
    print(f"Путь не найден: {e}")
except MTPTimeoutError:
    print("Устройство не отвечает — попробуйте winmtp.reset_com()")
except MTPCancelledError:
    print("Операция отменена пользователем")
except MTPError as e:
    print(f"MTP-ошибка: {e}  (HRESULT: {e.hresult})")
```

Иерархия:

```
MTPError (OSError)
├── WPDNotAvailableError
├── MTPDeviceNotFoundError
├── MTPPathNotFoundError     (также FileNotFoundError)
├── MTPFileExistsError       (также FileExistsError)
├── MTPDeviceLockedError     (также PermissionError)
├── MTPPermissionError       (также PermissionError)
├── MTPTimeoutError          (также TimeoutError)
└── MTPCancelledError
```

---

## Многопоточность

Библиотека потокобезопасна: все COM-вызовы маршалятся в выделенный MTA-поток, а публичные методы блокируются мьютексом. Пример с `ThreadPoolExecutor`:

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

Пример с Qt (`QThread`):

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

> Потокобезопасность не означает параллельную передачу по USB — это физически невозможно. Она означает корректную сериализацию вызовов: несколько потоков могут **вызывать** операции одновременно, но выполнятся они по очереди.

---

## Восстановление после зависаний

Если USB-кабель был отключён во время операции, MTP-стек может «зависнуть». Библиотека детектирует это через таймаут (обычно 20–60 с) и бросает `MTPTimeoutError`.

Для немедленного восстановления (например, в обработчике `WM_DEVICECHANGE`):

```python
import winmtp

# При отключении USB-устройства
def on_device_change():
    winmtp.reset_com()
```

Или через `MTPDevice`:

```python
device = winmtp.connect(0)
device.reset_com()
```

После `reset_com()` новый вызов автоматически пересоздаст COM-поток. **Поведение по умолчанию:** после зависания библиотека 2 минуты отвергает новые вызовы с `MTPTimeoutError`, чтобы не «застрять» в очереди. `reset_com()` сбрасывает этот кулдаун.

---

## Справочник API (краткий)

### Функции верхнего уровня (`winmtp.*`)

| Функция | Описание |
|---|---|
| `is_available() -> bool` | Есть ли WPD в системе (инициализирует COM-поток) |
| `list_devices() -> List[MTPDevice]` | Все подключённые устройства |
| `connect(target=0) -> MTPDevice` | `int` (индекс), `str` (имя или `device_id`) |
| `reset_com() -> None` | Пересоздать COM-поток |
| `is_mtp_path(obj) -> bool` | Проверить, что объект/строка — MTP-путь |

### `MTPDevice`

| Член | Описание |
|---|---|
| `device_id`, `name` | Идентификатор и дружественное имя |
| `total_bytes`, `free_bytes` | Суммарный и свободный объём (обновляется через `refresh_storage_info()`) |
| `root` | `MTPPath("mtp://<name>")` |
| `storages()` | Список хранилищ (`MTPPath`) |
| `is_connected()` | Подключено ли устройство |
| `is_locked()` | Заблокирован ли экран / режим «Только зарядка» |
| `refresh_storage_info() -> (total, free)` | Перезапросить объёмы |
| `session(read_only=False)` | Открыть `MTPSession` |
| `MTPDevice.list_all(use_cache=False)` | Все устройства (кэш TTL = 1.5 с) |
| `reset_com()` | Статический метод, см. выше |

### `MTPPath`

| Категория | Методы |
|---|---|
| **Навигация** | `name`, `stem`, `suffix`, `suffixes`, `parent`, `parents`, `with_name()`, `with_suffix()`, `/` |
| **Проверки** | `exists()`, `is_dir()`, `is_file()`, `is_symlink()` (всегда `False`), `stat()`, `resolve()` |
| **Обход** | `iterdir()`, `glob(pattern)`, `rglob(pattern)`, `walk()` |
| **Модификация** | `mkdir()`, `rename()`, `unlink()`, `rmdir()` |
| **Передача** | `download_to()`, `upload_from()` |
| **Данные** | `read_bytes()`, `read_text()`, `write_bytes()`, `write_text()` |
| **Прочее** | `to_uri()`, `from_uri()`, `.device` |

### `MTPSession`

| Метод | Что возвращает |
|---|---|
| `listdir(path)` | `List[MTPItem]` |
| `mkdir(path, parents, exist_ok)` | `str` (object_id) |
| `upload(local, remote, ...)` | `None` |
| `download(remote, local, ...)` | `Path` |
| `remove(path, recursive, ...)` | `None` |
| `rename(path, new_name)` | `None` |

---

## FAQ / Troubleshooting

### `WPDNotAvailableError` при запуске

На Windows N/Server нет `PortableDeviceApi.dll`. Установите **Media Feature Pack**.

### `MTPDeviceNotFoundError`

- Устройство не подключено или режим «Только зарядка». На Android опустите шторку → «USB» → «Передача файлов (MTP)».
- Устройство заблокировано (экран). Разблокируйте и повторите.

### `MTPDeviceLockedError` при `device.storages()`

То же самое: разблокируйте экран, выберите «Передача файлов (MTP)».

### Устройство «падает» при большом количестве файлов

Используйте `device.session()` — это сильно снижает нагрузку на MTP-стек (особенно на Huawei и Xiaomi).

### `MTPTimeoutError` при копировании

Большие файлы передаются потоково без таймаута. Если ошибка возникла — вероятно, устройство зависло. Попробуйте:

```python
winmtp.reset_com()
device = winmtp.connect(0)  # переподключитесь
```

### Слишком медленная передача большого количества мелких файлов

Это ограничение MTP-протокола. Ускорить можно через `device.session()`, но принципиально быстрее не станет — каждый файл — отдельная транзакция USB.

### `MTPFileExistsError` при upload

Либо передайте `overwrite=True` (по умолчанию), либо проверяйте существование через `(target_dir / name).exists()`.

---

## Лицензия

**MIT**. См. `LICENSE` в репозитории.

---

<p align="center">
  <sub>Сделано <a href="https://github.com/TermoRadiactiveCat">TermoRadiactiveCat</a> · Windows 7–11 · Python 3.8+</sub>
</p>