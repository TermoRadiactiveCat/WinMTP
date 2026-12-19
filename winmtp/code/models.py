"""
Модели данных библиотеки winmtp.
"""

import stat
from dataclasses import dataclass


@dataclass(frozen=True)
class MTPDeviceInfo:
    """Низкоуровневая сводка о подключенном MTP-устройстве."""

    device_id: str
    friendly_name: str
    total_bytes: int = 0
    free_bytes: int = 0


@dataclass(frozen=True)
class MTPItem:
    """Метаданные файла, папки или хранилища на MTP-устройстве."""

    device_id: str
    object_id: str
    parent_id: str
    name: str
    is_dir: bool
    size_bytes: int = 0
    mtime: float = 0.0
    ctime: float = 0.0


@dataclass(frozen=True)
class MTPStatResult:
    """
    Аналог os.stat_result для MTPPath.stat().
    Позволяет коду, написанному под pathlib.Path, обращаться к привычным
    атрибутам .st_size, .st_mtime, .st_ctime и .st_mode.
    """

    st_mode: int
    st_size: int
    st_mtime: float
    st_ctime: float
    st_atime: float = 0.0

    @classmethod
    def from_item(cls, item: MTPItem) -> "MTPStatResult":
        """Создает MTPStatResult из низкоуровневого объекта MTPItem."""
        mode = (stat.S_IFDIR | 0o755) if item.is_dir else (stat.S_IFREG | 0o644)
        ctime = item.ctime if item.ctime > 0 else item.mtime
        return cls(
            st_mode=mode,
            st_size=0 if item.is_dir else item.size_bytes,
            st_mtime=item.mtime,
            st_ctime=ctime,
            st_atime=item.mtime,
        )