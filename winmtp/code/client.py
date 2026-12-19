"""
Высокоуровневый клиент для работы с MTP-устройством и пакетными WPD-
сессиями.
"""

import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, List, Optional, Tuple, Union

from .exceptions import (
    MTPDeviceLockedError,
    MTPDeviceNotFoundError,
    MTPPathNotFoundError,
    WPDNotAvailableError,
)
from .models import MTPDeviceInfo, MTPItem

if TYPE_CHECKING:
    from .path import MTPPath


class MTPSession:
    """
    Контекстный менеджер для выполнения серии операций в ОДНОЙ открытой WPD-сессии.
    Избавляет от накладных расходов на постоянное открытие/закрытие устройства
    при массовом копировании, создании папок или удалении.

    Пример::

        with device.session() as s:
            s.mkdir("Internal shared storage/Backup", parents=True)
            s.upload(
                "local.txt",
                "Internal shared storage/Backup/local.txt",
            )
    """

    def __init__(self, device: "MTPDevice", read_only: bool = False) -> None:
        self._device = device
        self._read_only = read_only
        self._session_id: Optional[str] = None
        self._lock = threading.RLock()

    def __enter__(self) -> "MTPSession":
        from .._wpd.session import open_persistent_session

        with self._lock:
            if self._session_id is not None:
                raise RuntimeError("MTPSession is already open")
            self._session_id = open_persistent_session(
                device_id=self._device.device_id,
                read_only=self._read_only,
            )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def close(self) -> None:
        """Закрывает WPD-сессию и освобождает COM-интерфейсы."""
        from .._wpd.session import close_persistent_session

        with self._lock:
            if self._session_id is not None:
                sid = self._session_id
                self._session_id = None
                close_persistent_session(sid)

    def _require_open(self) -> str:
        if self._session_id is None:
            raise RuntimeError(
                "MTPSession is not open. Use 'with device.session() as s:'"
            )
        return self._session_id

    @staticmethod
    def _split_segments(
        remote_path: Union[str, "MTPPath"],
    ) -> List[str]:
        from .path import MTPPath

        if isinstance(remote_path, MTPPath):
            if remote_path.device_id != "":
                return list(remote_path.segments)

        raw = str(remote_path).strip()
        if raw.startswith("mtp://") or raw.startswith("mtp:/"):
            # Отрезаем схему и имя устройства:
            # mtp://DeviceName/seg1/seg2 -> seg1/seg2
            stripped = (
                raw.replace("mtp://", "")
                .replace("mtp:/", "")
                .strip("/")
            )
            parts = [p for p in stripped.split("/") if p]
            return parts[1:] if len(parts) > 1 else []

        parts = raw.replace("\\", "/").split("/")
        return [p for p in parts if p and p != "."]

    def listdir(
        self,
        remote_path: Union[str, "MTPPath"] = "",
    ) -> List[MTPItem]:
        """Возвращает содержимое папки на устройстве в текущей сессии."""
        from .._wpd.session import session_list_dir

        sid = self._require_open()
        segments = self._split_segments(remote_path)
        return session_list_dir(sid, segments)

    def mkdir(
        self,
        remote_path: Union[str, "MTPPath"],
        parents: bool = False,
        exist_ok: bool = False,
    ) -> str:
        """
        Создает папку на устройстве в рамках текущей сессии.
        Возвращает object_id созданной или найденной папки.
        """
        from .._wpd.session import session_mkdir

        sid = self._require_open()
        segments = self._split_segments(remote_path)
        if not segments:
            raise ValueError("Cannot create root DEVICE folder")
        return session_mkdir(
            session_id=sid,
            segments=segments,
            parents=parents,
            exist_ok=exist_ok,
        )

    def upload(
        self,
        local_path: Union[str, Path],
        remote_path: Union[str, "MTPPath"],
        overwrite: bool = True,
        on_progress: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        """
        Загружает локальный файл на устройство по указанному пути
        (например, 'Internal shared storage/Download/file.zip').
        """
        from .._wpd.session import session_upload_file

        sid = self._require_open()
        src = Path(local_path)
        if not src.is_file():
            raise FileNotFoundError(f"Local file not found: {src}")
        segments = self._split_segments(remote_path)
        if len(segments) < 2:
            raise ValueError(
                "Target path must include storage and file name "
                "(e.g. 'Internal shared storage/file.txt')"
            )
        folder_segments = segments[:-1]
        file_name = segments[-1]
        session_upload_file(
            session_id=sid,
            folder_segments=folder_segments,
            local_path=str(src),
            file_name=file_name,
            overwrite=overwrite,
            on_progress=on_progress,
            cancel_check=cancel_check,
        )

    def download(
        self,
        remote_path: Union[str, "MTPPath"],
        local_path: Union[str, Path],
        overwrite: bool = True,
        on_progress: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """Скачивает файл с устройства на локальный диск в текущей сессии."""
        from .._wpd.session import session_download_file

        sid = self._require_open()
        dst = Path(local_path)
        if dst.exists() and not overwrite:
            raise FileExistsError(
                f"Destination file already exists: {dst}"
            )
        segments = self._split_segments(remote_path)
        if not segments:
            raise MTPPathNotFoundError("Cannot download root DEVICE object")
        dst.parent.mkdir(parents=True, exist_ok=True)
        session_download_file(
            session_id=sid,
            segments=segments,
            local_path=str(dst),
            on_progress=on_progress,
            cancel_check=cancel_check,
        )
        return dst

    def download_folder(
        self,
        remote_path: Union[str, "MTPPath"],
        local_path: Union[str, Path],
        overwrite: bool = True,
        on_progress: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """
        Рекурсивно скачивает папку с MTP-устройства на локальный диск.
        Использует только существующие listdir/download, не меняет поведение
        файловых операций.
        """
        self._require_open()
        dst = Path(local_path)
        dst.mkdir(parents=True, exist_ok=True)

        def _download_dir(remote_dir, local_dir: Path) -> None:
            for item in self.listdir(remote_dir):
                remote_child = f"{remote_dir}/{item.name}".replace("//", "/")
                local_child = local_dir / item.name
                if item.is_dir:
                    local_child.mkdir(parents=True, exist_ok=True)
                    _download_dir(remote_child, local_child)
                else:
                    self.download(
                        remote_child,
                        local_child,
                        overwrite=overwrite,
                        on_progress=on_progress,
                        cancel_check=cancel_check,
                    )

        _download_dir(remote_path, dst)
        return dst

    def upload_folder(
        self,
        local_path: Union[str, Path],
        remote_path: Union[str, "MTPPath"],
        overwrite: bool = True,
        on_progress: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> "MTPPath":
        """
        Рекурсивно загружает локальную папку на MTP-устройство.
        Создаёт удалённые папки через mkdir(..., parents=True) и загружает
        файлы через upload. Ничего не удаляет на устройстве.
        """
        self._require_open()
        src = Path(local_path)
        if not src.is_dir():
            raise NotADirectoryError(f"Local path is not a directory: {src}")

        self.mkdir(remote_path, parents=True, exist_ok=True)

        for entry in src.iterdir():
            remote_child = f"{remote_path}/{entry.name}".replace("//", "/")
            if entry.is_dir():
                self.upload_folder(
                    entry,
                    remote_child,
                    overwrite=overwrite,
                    on_progress=on_progress,
                    cancel_check=cancel_check,
                )
            else:
                self.upload(
                    entry,
                    remote_child,
                    overwrite=overwrite,
                    on_progress=on_progress,
                    cancel_check=cancel_check,
                )

        from .path import MTPPath

        return MTPPath.from_uri(f"mtp://{self._device.name}/{remote_path}")

    def remove(
        self,
        remote_path: Union[str, "MTPPath"],
        recursive: bool = False,
        on_progress: Optional[Callable[[str, int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        """
        Удаляет файл или папку на устройстве (снизу вверх в рамках этой же сессии).
        """
        from .._wpd.session import session_delete

        sid = self._require_open()
        segments = self._split_segments(remote_path)
        if not segments:
            raise ValueError("Cannot delete root DEVICE object")
        session_delete(
            session_id=sid,
            segments=segments,
            recursive=recursive,
            on_progress=on_progress,
            cancel_check=cancel_check,
        )

    def rename(
        self,
        remote_path: Union[str, "MTPPath"],
        new_name: str,
    ) -> None:
        """Переименовывает файл или папку в рамках текущей сессии."""
        from .._wpd.session import session_rename

        sid = self._require_open()
        segments = self._split_segments(remote_path)
        if not segments:
            raise ValueError("Cannot rename root DEVICE object")
        if not new_name or "/" in new_name or "\\" in new_name:
            raise ValueError(f"Invalid new name: {new_name!r}")
        session_rename(
            session_id=sid,
            segments=segments,
            new_name=new_name,
        )


class MTPDevice:
    """
    Представляет подключенное MTP/WPD-устройство.
    Потокобезопасен: все обращения к WPD проксируются в выделенный COM-поток.
    """

    # Внутренний кэш списка устройств (TTL = 1.5 сек), чтобы частые
    # вызовы path.exists() не перегружали шину USB/WPD.
    _cache_lock = threading.Lock()
    _cached_devices: List[MTPDeviceInfo] = []
    _cache_timestamp: float = 0.0
    _CACHE_TTL: float = 1.5

    def __init__(
        self,
        device_id: str,
        name: str,
        total_bytes: int = 0,
        free_bytes: int = 0,
    ) -> None:
        self.device_id = device_id
        self.name = name
        self.total_bytes = total_bytes
        self.free_bytes = free_bytes

    @classmethod
    def list_all(cls, use_cache: bool = False) -> List["MTPDevice"]:
        """
        Возвращает список всех подключенных MTP-устройств.
        Если use_cache=True и данные свежее 1.5 сек, возвращает из кэша
        без опроса WPD.
        """
        from .._wpd.com_thread import ensure_wpd_initialized
        from .._wpd.session import get_connected_devices

        if not ensure_wpd_initialized():
            raise WPDNotAvailableError(
                "Windows Portable Devices (WPD) API is not available "
                "on this system"
            )

        now = time.monotonic()
        with cls._cache_lock:
            cache_valid = (
                use_cache
                and cls._cached_devices
                and (now - cls._cache_timestamp) < cls._CACHE_TTL
            )
            if cache_valid:
                raw_list = list(cls._cached_devices)
            else:
                raw_list = get_connected_devices()
                cls._cached_devices = list(raw_list)
                cls._cache_timestamp = time.monotonic()

        return [
            cls(
                device_id=info.device_id,
                name=info.friendly_name,
                total_bytes=info.total_bytes,
                free_bytes=info.free_bytes,
            )
            for info in raw_list
        ]

    @classmethod
    def _get_cached_infos(cls) -> List[MTPDeviceInfo]:
        """Возвращает актуальный или закэшированный список MTPDeviceInfo."""
        now = time.monotonic()
        with cls._cache_lock:
            if cls._cached_devices and (
                (now - cls._cache_timestamp) < cls._CACHE_TTL
            ):
                return list(cls._cached_devices)

        # Обновляем кэш через list_all
        cls.list_all(use_cache=False)
        with cls._cache_lock:
            return list(cls._cached_devices)

    @property
    def root(self) -> "MTPPath":
        """Возвращает корневой MTPPath устройства (object_id='DEVICE')."""
        from .path import MTPPath

        return MTPPath(
            device_id=self.device_id,
            device_name=self.name,
            object_id="DEVICE",
            segments=[],
            is_dir_flag=True,
            ancestors=[("DEVICE", self.name)],
        )

    def is_connected(self) -> bool:
        """
        Проверяет, подключено ли устройство к компьютеру в данный момент.
        """
        try:
            devices = self.list_all(use_cache=True)
            return any(d.device_id == self.device_id for d in devices)
        except Exception:
            return False

    def is_locked(self) -> bool:
        """
        Проверяет, заблокировано ли устройство (на Android/iOS при
        заблокированном экране или режиме 'Только зарядка' корень DEVICE
        не возвращает хранилищ).
        """
        from .._wpd.session import list_dir

        if not self.is_connected():
            raise MTPDeviceNotFoundError(
                f"Device '{self.name}' is disconnected"
            )
        storages = list_dir(self.device_id, "DEVICE")
        return len(storages) == 0

    def refresh_storage_info(self) -> Tuple[int, int]:
        """
        Заново запрашивает общий и свободный объём памяти всех хранилищ.
        Обновляет поля self.total_bytes и self.free_bytes и возвращает
        кортеж (total, free).
        """
        from .._wpd.session import get_device_storage_stats

        total_b, free_b = get_device_storage_stats(self.device_id)
        self.total_bytes = total_b
        self.free_bytes = free_b
        return total_b, free_b

    def storages(self) -> List["MTPPath"]:
        """
        Возвращает список корневых хранилищ устройства
        (например, [MTPPath('mtp://Pixel 7/Internal shared storage')]).
        """
        items = list(self.root.iterdir())
        if not items and self.is_connected():
            raise MTPDeviceLockedError(
                f"Device '{self.name}' has no accessible storages. "
                "Unlock the screen and select 'File Transfer (MTP)' mode."
            )
        return items

    def session(self, read_only: bool = False) -> MTPSession:
        """
        Открывает постоянную WPD-сессию для выполнения группы операций.
        """
        return MTPSession(self, read_only=read_only)

    @staticmethod
    def reset_com() -> None:
        """Сбрасывает зависший фоновый COM-поток."""
        from .._wpd.com_thread import reset_com_thread

        reset_com_thread()

    def __repr__(self) -> str:
        return (
            f"MTPDevice(name={self.name!r}, "
            f"free_bytes={self.free_bytes}, "
            f"total_bytes={self.total_bytes})"
        )

    def __eq__(self, other: object) -> bool:
        if isinstance(other, MTPDevice):
            return self.device_id == other.device_id
        return False

    def __hash__(self) -> int:
        return hash(self.device_id)