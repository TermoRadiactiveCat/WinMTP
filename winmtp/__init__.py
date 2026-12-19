"""
winmtp — синхронная и потокобезопасная Python-библиотека для работы
с Windows Portable Devices (MTP/WPD) на Windows 7–11.
"""

from pathlib import Path
from typing import List, Union

from .code.client import MTPDevice, MTPSession
from .code.exceptions import (
    MTPCancelledError,
    MTPDeviceLockedError,
    MTPDeviceNotFoundError,
    MTPError,
    MTPFileExistsError,
    MTPPathNotFoundError,
    MTPPermissionError,
    MTPTimeoutError,
    WPDNotAvailableError,
)
from .code.models import MTPDeviceInfo, MTPStatResult
from .code.path import MTPPath, is_mtp_path
from ._wpd.com_thread import reset_com_thread as reset_com, ensure_wpd_initialized as is_available


def to_app_path(path) -> Union[Union[Path, MTPPath], str]:
    if path is None:
        return None
    if isinstance(path, (MTPPath, Path)):
        return path
    s = str(path).strip()
    if not s or s == ".":
        return None
    if is_mtp_path(s):
        return MTPPath.from_uri(s, resolve=True)
    return Path(s)

__version__ = "0.1.3"
__author__ = "TermoRadiactiveCat"

__all__ = [
    # Метаданные
    "__version__",
    # Функции верхнего уровня
    "is_available",
    "list_devices",
    "connect",
    "reset_com",
    "is_mtp_path",
    # Основные классы
    "MTPDevice",
    "MTPSession",
    "MTPPath",
    # Модели данных
    "MTPDeviceInfo",
    "MTPStatResult",
    # Исключения
    "MTPError",
    "WPDNotAvailableError",
    "MTPDeviceNotFoundError",
    "MTPPathNotFoundError",
    "MTPFileExistsError",
    "MTPDeviceLockedError",
    "MTPPermissionError",
    "MTPTimeoutError",
    "MTPCancelledError",
]


def is_available() -> bool:
    """
    Проверяет, доступен ли интерфейс Windows Portable Devices (WPD) в системе.
    Инициализирует COM-поток при первом вызове.
    """
    from ._wpd.com_thread import ensure_wpd_initialized

    return ensure_wpd_initialized()


def list_devices() -> List[MTPDevice]:
    """
    Возвращает список всех подключенных в данный момент MTP/WPD-устройств.
    """
    return MTPDevice.list_all()


def connect(target: Union[str, int] = 0) -> MTPDevice:
    """
    Подключается к MTP-устройству по индексу, отображаемому имени или device_id.

    Аргументы:
        target:
            - int: индекс устройства в списке подключенных (по умолчанию 0 — первое).
            - str: дружественное имя устройства (без учета регистра, например "Pixel 7")
                   или полный системный device_id (\\\\?\\usb#...).

    Исключения:
        WPDNotAvailableError: если WPD не поддерживается в системе.
        MTPDeviceNotFoundError: если устройство не найдено.
    """
    devices = list_devices()
    if not devices:
        raise MTPDeviceNotFoundError("No MTP devices connected")

    if isinstance(target, int):
        if 0 <= target < len(devices):
            return devices[target]
        raise MTPDeviceNotFoundError(
            f"MTP device index {target} out of range (found {len(devices)} device(s))"
        )

    if isinstance(target, str):
        query = target.strip()
        if not query:
            raise ValueError("Device name or ID cannot be empty")

        # 1. Точное совпадение по системному device_id
        for dev in devices:
            if dev.device_id.lower() == query.lower():
                return dev

        # 2. Точное совпадение по дружественному имени (без учета регистра)
        for dev in devices:
            if dev.name.lower() == query.lower():
                return dev

        # 3. Частичное совпадение по имени (например, "Pixel" -> "Pixel 7")
        for dev in devices:
            if query.lower() in dev.name.lower():
                return dev

        raise MTPDeviceNotFoundError(f"MTP device '{target}' not found")

    raise TypeError(f"Expected int or str for target, got {type(target).__name__}")


def reset_com() -> None:
    """
    Принудительно сбрасывает зависший фоновый COM-поток.
    Рекомендуется вызывать при получении системного события отключения USB-устройства
    (WM_DEVICECHANGE), если предыдущая операция зависла.
    """
    from ._wpd.com_thread import reset_com_thread

    reset_com_thread()