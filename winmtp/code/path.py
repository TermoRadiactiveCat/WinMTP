"""
Path-совместимый класс MTPPath для навигации и файловых операций
на MTP-устройствах.
"""

import fnmatch
import os
import posixpath
import tempfile
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Iterator,
    List,
    Optional,
    Tuple,
    Union,
)

from .exceptions import (
    MTPDeviceNotFoundError,
    MTPFileExistsError,
    MTPPathNotFoundError,
)
from .models import MTPItem, MTPStatResult

if TYPE_CHECKING:
    from .client import MTPDevice


def is_mtp_path(path: Any) -> bool:
    """Проверяет, является ли объект или строка виртуальным MTP-путем."""
    if isinstance(path, MTPPath):
        return True
    if isinstance(path, str):
        return path.startswith("mtp://") or path.startswith("mtp:/")
    return False


class MTPPath:
    """
    Path-совместимая обертка для путей на MTP/WPD-устройствах (mtp://...).
    Поддерживает навигацию через оператор '/', ленивое разрешение
    ObjectID, обход директорий (iterdir, glob, walk) и потоковую
    передачу файлов.
    """

    def __init__(
        self,
        device_id: str,
        device_name: Optional[str] = None,
        object_id: str = "",
        segments: Optional[List[str]] = None,
        is_dir_flag: Optional[bool] = None,
        size_bytes: int = 0,
        mtime: float = 0.0,
        ctime: float = 0.0,
        ancestors: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        # Позволяет вызывать MTPPath("mtp://Pixel 7/DCIM") напрямую
        if device_name is None and (
            device_id.startswith("mtp://")
            or device_id.startswith("mtp:/")
        ):
            parsed = self._parse_uri_lazy(device_id)
            self.device_id = parsed.device_id
            self.device_name = parsed.device_name
            self.object_id = parsed.object_id
            self.segments = parsed.segments
            self._is_dir = parsed._is_dir
            self.size_bytes = parsed.size_bytes
            self.mtime = parsed.mtime
            self.ctime = parsed.ctime
            self.ancestors = parsed.ancestors
            return

        if not device_name:
            raise ValueError(
                "device_name is required when constructing MTPPath "
                "from device_id"
            )

        self.device_id: str = device_id
        self.device_name: str = device_name
        self.object_id: str = object_id
        self.segments: List[str] = list(segments) if segments else []
        self._is_dir: Optional[bool] = (
            True
            if (not self.segments and is_dir_flag is None)
            else is_dir_flag
        )
        self.size_bytes: int = size_bytes
        self.mtime: float = mtime
        self.ctime: float = ctime
        self.ancestors: List[Tuple[str, str]] = (
            list(ancestors) if ancestors else []
        )

    # =========================================================================
    # ВНУТРЕННИЙ РЕЗОЛВИНГ И КЭШ МЕТАДАННЫХ
    # =========================================================================

    @classmethod
    def _parse_uri_lazy(cls, uri: str) -> "MTPPath":
        """Создает MTPPath из строки URI без немедленного обращения к WPD."""
        from .client import MTPDevice

        raw = uri.replace("mtp://", "").replace("mtp:/", "").strip("/")
        parts = [p for p in raw.split("/") if p]
        if not parts:
            raise ValueError(f"Invalid or empty MTP URI: {uri!r}")

        dev_name = parts[0]
        rel_segments = parts[1:]

        infos = MTPDevice._get_cached_infos()
        target_dev = next(
            (d for d in infos if d.friendly_name.lower() == dev_name.lower()),
            None,
        )
        if target_dev is None:
            raise MTPDeviceNotFoundError(
                f"MTP device '{dev_name}' is not connected"
            )

        ancestors: List[Tuple[str, str]] = [
            ("DEVICE", target_dev.friendly_name)
        ]
        for seg in rel_segments:
            ancestors.append(("", seg))

        return cls(
            device_id=target_dev.device_id,
            device_name=target_dev.friendly_name,
            object_id="DEVICE" if not rel_segments else "",
            segments=rel_segments,
            is_dir_flag=True if not rel_segments else None,
            ancestors=ancestors,
        )

    def _resolve_item(self) -> MTPItem:
        """
        Разрешает актуальный MTPItem по сегментам пути и кэширует
        object_id, тип объекта, размер и время модификации.
        """
        from .._wpd.session import resolve_path_item

        if not self.segments:
            item = MTPItem(
                device_id=self.device_id,
                object_id="DEVICE",
                parent_id="",
                name=self.device_name,
                is_dir=True,
                size_bytes=0,
                mtime=0.0,
                ctime=0.0,
            )
            self.object_id = "DEVICE"
            self._is_dir = True
            return item

        item = resolve_path_item(self.device_id, self.segments)
        self.object_id = item.object_id
        self._is_dir = item.is_dir
        self.size_bytes = item.size_bytes
        self.mtime = item.mtime
        self.ctime = item.ctime
        if self.ancestors and len(self.ancestors) == len(self.segments) + 1:
            self.ancestors[-1] = (item.object_id, item.name)
        return item

    def _ensure_object_id(self) -> str:
        """
        Возвращает валидный object_id, при необходимости разрешая путь
        на устройстве.
        """
        if not self.segments:
            self.object_id = "DEVICE"
            return "DEVICE"
        if not self.object_id:
            self._resolve_item()
        return self.object_id

    @property
    def device(self) -> "MTPDevice":
        """Возвращает экземпляр MTPDevice, которому принадлежит путь."""
        from .client import MTPDevice

        infos = MTPDevice._get_cached_infos()
        info = next((d for d in infos if d.device_id == self.device_id), None)
        if info is not None:
            return MTPDevice(
                device_id=info.device_id,
                name=info.friendly_name,
                total_bytes=info.total_bytes,
                free_bytes=info.free_bytes,
            )
        return MTPDevice(device_id=self.device_id, name=self.device_name)

    # =========================================================================
    # СВОЙСТВА, СОВМЕСТИМЫЕ С PATHLIB.PATH
    # =========================================================================

    @property
    def name(self) -> str:
        """Имя текущего файла/папки или имя устройства в корне."""
        if self.segments:
            return self.segments[-1]
        return self.device_name

    @property
    def suffix(self) -> str:
        """
        Расширение файла (например, '.jpg')
        или пустая строка для папок.
        """
        if self._is_dir is True:
            return ""
        _, ext = posixpath.splitext(self.name)
        return ext

    @property
    def suffixes(self) -> List[str]:
        """Список всех расширений файла (например, ['.tar', '.gz'])."""
        if self._is_dir is True:
            return []
        name = self.name
        if name.endswith("."):
            return []
        name = name.lstrip(".")
        return ["." + ext for ext in name.split(".")[1:]]

    @property
    def stem(self) -> str:
        """Имя файла без последнего расширения."""
        if self._is_dir is True:
            return self.name
        root, _ = posixpath.splitext(self.name)
        return root

    @property
    def parent(self) -> "MTPPath":
        """Возвращает родительскую директорию (в корне возвращает себя)."""
        if not self.segments:
            return self

        new_segments = self.segments[:-1]
        new_ancestors = self.ancestors[:-1] if self.ancestors else []
        parent_oid = (
            new_ancestors[-1][0]
            if new_ancestors
            else ("DEVICE" if not new_segments else "")
        )

        return MTPPath(
            device_id=self.device_id,
            device_name=self.device_name,
            object_id=parent_oid,
            segments=new_segments,
            is_dir_flag=True,
            ancestors=new_ancestors,
        )

    @property
    def parents(self) -> List["MTPPath"]:
        """Список всех родительских MTPPath от ближайшего к корню."""
        res: List[MTPPath] = []
        curr = self
        while curr.segments:
            curr = curr.parent
            res.append(curr)
        return res

    def with_name(self, name: str) -> "MTPPath":
        """Возвращает новый путь с измененным именем файла/папки."""
        if not self.segments:
            raise ValueError(f"{self!r} has an empty path name")
        if not name or "/" in name or "\\" in name:
            raise ValueError(f"Invalid name {name!r}")
        return self.parent / name

    def with_suffix(self, suffix: str) -> "MTPPath":
        """Возвращает новый путь с измененным расширением файла."""
        if not self.segments:
            raise ValueError(f"{self!r} has an empty path name")
        if suffix and (not suffix.startswith(".") or suffix == "."):
            raise ValueError(f"Invalid suffix {suffix!r}")
        return self.with_name(self.stem + suffix)

    # =========================================================================
    # ПРОВЕРКИ И МЕТАДАННЫЕ
    # =========================================================================

    def exists(self) -> bool:
        """Проверяет, существует ли путь на подключенном MTP-устройстве."""
        from .client import MTPDevice

        if not self.device_id:
            return False

        infos = MTPDevice._get_cached_infos()
        if not any(d.device_id == self.device_id for d in infos):
            return False

        if not self.segments:
            return True

        try:
            self._resolve_item()
            return True
        except MTPPathNotFoundError:
            return False

    def is_dir(self) -> bool:
        """Возвращает True, если объект является папкой или хранилищем."""
        if not self.segments:
            return True
        if self._is_dir is not None and self.object_id:
            return self._is_dir
        try:
            return self._resolve_item().is_dir
        except MTPPathNotFoundError:
            return False

    def is_file(self) -> bool:
        """Возвращает True, если объект является файлом."""
        if not self.segments:
            return False
        if self._is_dir is not None and self.object_id:
            return not self._is_dir
        try:
            return not self._resolve_item().is_dir
        except MTPPathNotFoundError:
            return False

    def is_symlink(self) -> bool:
        return False

    def stat(self) -> MTPStatResult:
        """
        Возвращает объект MTPStatResult
        (st_size, st_mtime, st_ctime, st_mode).
        """
        item = self._resolve_item()
        return MTPStatResult.from_item(item)

    def resolve(self) -> "MTPPath":
        """
        Принудительно разрешает object_id и метаданные пути на устройстве.
        """
        self._resolve_item()
        return self

    # =========================================================================
    # КОНСТРУИРОВАНИЕ ДОЧЕРНИХ ПУТЕЙ
    # =========================================================================

    def child(
        self,
        name: str,
        object_id: str,
        is_dir: bool,
        size_bytes: int = 0,
        mtime: float = 0.0,
        ctime: float = 0.0,
    ) -> "MTPPath":
        """Создает дочерний MTPPath с известными метаданными и ObjectID."""
        new_ancestors = list(self.ancestors)
        if not new_ancestors:
            new_ancestors.append(("DEVICE", self.device_name))
        new_ancestors.append((object_id, name))
        return MTPPath(
            device_id=self.device_id,
            device_name=self.device_name,
            object_id=object_id,
            segments=self.segments + [name],
            is_dir_flag=is_dir,
            size_bytes=size_bytes,
            mtime=mtime,
            ctime=ctime,
            ancestors=new_ancestors,
        )

    def __truediv__(self, other: Union[str, Path]) -> "MTPPath":
        """Поддержка оператора '/' для построения дочернего пути."""
        parts = [
            p
            for p in str(other).replace("\\", "/").split("/")
            if p and p != "."
        ]
        if not parts:
            return self
        new_ancestors = list(self.ancestors)
        if not new_ancestors:
            new_ancestors.append(("DEVICE", self.device_name))
        for p in parts:
            new_ancestors.append(("", p))
        return MTPPath(
            device_id=self.device_id,
            device_name=self.device_name,
            object_id="",
            segments=self.segments + parts,
            is_dir_flag=None,
            ancestors=new_ancestors,
        )

    # =========================================================================
    # ОБХОД ДИРЕКТОРИЙ (ITERDIR / GLOB / WALK)
    # =========================================================================

    def iterdir(self) -> Iterator["MTPPath"]:
        """Перебирает непосредственных потомков папки или устройства."""
        from .._wpd.session import list_dir

        oid = self._ensure_object_id()
        if self._is_dir is False:
            raise NotADirectoryError(f"Not a directory: {self.to_uri()}")
        items = list_dir(self.device_id, oid)
        for item in items:
            yield self.child(
                name=item.name,
                object_id=item.object_id,
                is_dir=item.is_dir,
                size_bytes=item.size_bytes,
                mtime=item.mtime,
                ctime=item.ctime,
            )

    def glob(self, pattern: str) -> Iterator["MTPPath"]:
        """
        Ищет файлы и папки в текущей директории по glob-шаблону
        (например, '*.jpg').
        """
        if not pattern:
            raise ValueError("Unacceptable pattern: ''")
        if "**" in pattern:
            # Поддержка рекурсивного шаблона '**/*.jpg'
            sub_pattern = pattern.split("**", 1)[-1].lstrip("/\\") or "*"
            yield from self.rglob(sub_pattern)
            return
        pat_lower = pattern.lower()
        for entry in self.iterdir():
            if fnmatch.fnmatchcase(entry.name.lower(), pat_lower):
                yield entry

    def rglob(self, pattern: str) -> Iterator["MTPPath"]:
        """Рекурсивно ищет файлы и папки по шаблону во всех подпапках."""
        if not pattern:
            raise ValueError("Unacceptable pattern: ''")
        pat_lower = pattern.lower()
        for _root_dir, dirs, files in self.walk():
            for d in dirs:
                if fnmatch.fnmatchcase(d.name.lower(), pat_lower):
                    yield d
            for f in files:
                if fnmatch.fnmatchcase(f.name.lower(), pat_lower):
                    yield f

    def walk(
        self,
    ) -> Iterator[Tuple["MTPPath", List["MTPPath"], List["MTPPath"]]]:
        """
        Рекурсивно обходит дерево каталогов сверху вниз
        (аналог Path.walk() в Python 3.12).
        На каждом шаге отдает кортеж
        (dirpath, dirnames_paths, filenames_paths).
        """
        dirs: List[MTPPath] = []
        files: List[MTPPath] = []
        for entry in self.iterdir():
            if entry.is_dir():
                dirs.append(entry)
            else:
                files.append(entry)
        yield self, dirs, files
        for d in dirs:
            yield from d.walk()

    # =========================================================================
    # МОДИФИКАЦИЯ ФАЙЛОВОЙ СИСТЕМЫ УСТРОЙСТВА
    # =========================================================================

    def mkdir(
        self,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        """Создает папку на устройстве."""
        from .._wpd.session import resolve_or_create_folder

        if not self.segments:
            if exist_ok:
                return
            raise MTPFileExistsError(
                f"Root device already exists: {self.to_uri()}"
            )

        if not parents:
            parent_path = self.parent
            if not parent_path.segments:
                raise ValueError(
                    "Cannot create folder directly in DEVICE root"
                )
            parent_oid = parent_path._ensure_object_id()
            # Проверяем существование
            if self.exists():
                if exist_ok and self.is_dir():
                    return
                raise MTPFileExistsError(
                    f"Path already exists: {self.to_uri()}"
                )
            oid = resolve_or_create_folder(
                device_id=self.device_id,
                segments=self.segments,
                create_missing=True,
                base_parent_oid=parent_oid,
                start_index=len(self.segments) - 1,
            )
            self.object_id = oid
            self._is_dir = True
            return

        # parents=True
        if self.exists():
            if exist_ok and self.is_dir():
                return
            raise MTPFileExistsError(
                f"Path already exists: {self.to_uri()}"
            )
        oid = resolve_or_create_folder(
            device_id=self.device_id,
            segments=self.segments,
            create_missing=True,
        )
        self.object_id = oid
        self._is_dir = True

    def rename(self, new_name: str) -> "MTPPath":
        """
        Переименовывает текущий файл или папку
        и возвращает обновленный MTPPath.
        """
        from .._wpd.session import rename_object

        if not self.segments:
            raise ValueError("Cannot rename root DEVICE object")
        if not new_name or "/" in new_name or "\\" in new_name:
            raise ValueError(f"Invalid new name: {new_name!r}")

        oid = self._ensure_object_id()
        rename_object(self.device_id, oid, new_name)
        new_segments = self.segments[:-1] + [new_name]
        new_ancestors = list(self.ancestors)
        if new_ancestors:
            new_ancestors[-1] = (oid, new_name)
        return MTPPath(
            device_id=self.device_id,
            device_name=self.device_name,
            object_id=oid,
            segments=new_segments,
            is_dir_flag=self._is_dir,
            size_bytes=self.size_bytes,
            mtime=self.mtime,
            ctime=self.ctime,
            ancestors=new_ancestors,
        )

    def unlink(self, missing_ok: bool = False) -> None:
        """Удаляет файл на устройстве."""
        from .._wpd.session import delete_object

        if not self.segments:
            raise ValueError("Cannot unlink root DEVICE object")
        try:
            item = self._resolve_item()
        except MTPPathNotFoundError:
            if missing_ok:
                return
            raise
        if item.is_dir:
            raise IsADirectoryError(f"Is a directory: {self.to_uri()}")
        delete_object(self.device_id, item.object_id)
        self.object_id = ""

    def rmdir(
        self,
        recursive: bool = False,
        on_progress: Optional[Callable[[str, int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        """
        Удаляет папку на устройстве.
        Если recursive=True — удаляет папку со всем содержимым снизу вверх
        в одной WPD-сессии (безопасно для Huawei/Xiaomi).
        """
        from .._wpd.session import delete_tree_in_single_session, list_dir

        if not self.segments:
            raise ValueError("Cannot remove root DEVICE object")

        item = self._resolve_item()
        if not item.is_dir:
            raise NotADirectoryError(f"Not a directory: {self.to_uri()}")

        if not recursive:
            children = list_dir(self.device_id, item.object_id)
            if children:
                raise OSError(
                    f"Directory not empty: {self.to_uri()}"
                )

        delete_tree_in_single_session(
            device_id=self.device_id,
            segments=self.segments,
            fallback_oid=item.object_id,
            is_dir_hint=True,
            progress_cb=on_progress,
            cancel_check=cancel_check,
        )
        self.object_id = ""

    # =========================================================================
    # ПЕРЕДАЧА ФАЙЛОВ И РАБОТА С ДАННЫМИ
    # =========================================================================

    def download_to(
        self,
        dest: Union[str, Path],
        overwrite: bool = True,
        on_progress: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """
        Скачивает файл с MTP-устройства на локальный диск.
        Если dest указывает на существующую папку, файл сохраняется внутрь
        неё с оригинальным именем.
        """
        from .._wpd.session import download_file

        item = self._resolve_item()
        if item.is_dir:
            raise IsADirectoryError(
                f"Cannot download directory directly: {self.to_uri()}"
            )

        target = Path(dest)
        if target.exists() and target.is_dir():
            target = target / item.name
        if target.exists() and not overwrite:
            raise FileExistsError(
                f"Destination file already exists: {target}"
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        download_file(
            device_id=self.device_id,
            object_id=item.object_id,
            local_path=str(target),
            total_size=item.size_bytes,
            progress_cb=on_progress,
            cancel_check=cancel_check,
        )
        return target

    def upload_from(
        self,
        src: Union[str, Path],
        name: Optional[str] = None,
        overwrite: bool = True,
        on_progress: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> "MTPPath":
        """
        Загружает локальный файл в текущую папку на MTP-устройстве.
        Возвращает MTPPath загруженного файла.
        """
        from .._wpd.session import upload_file

        local_file = Path(src)
        if not local_file.is_file():
            raise FileNotFoundError(
                f"Local file not found: {local_file}"
            )

        if not self.segments:
            raise ValueError(
                "Cannot upload directly to DEVICE root. "
                "Select a storage or folder."
            )

        folder_item = self._resolve_item()
        if not folder_item.is_dir:
            raise NotADirectoryError(
                f"Target is not a directory: {self.to_uri()}"
            )

        target_name = name or local_file.name
        new_oid = upload_file(
            device_id=self.device_id,
            parent_object_id=folder_item.object_id,
            local_path=str(local_file),
            file_name=target_name,
            overwrite=overwrite,
            progress_cb=on_progress,
            cancel_check=cancel_check,
        )
        return self.child(
            name=target_name,
            object_id=new_oid,
            is_dir=False,
            size_bytes=local_file.stat().st_size,
        )

    def read_bytes(self) -> bytes:
        """Читает содержимое файла с устройства в память в виде bytes."""
        fd, tmp_path = tempfile.mkstemp(prefix="winmtp_read_")
        os.close(fd)
        try:
            self.download_to(tmp_path, overwrite=True)
            with open(tmp_path, "rb") as f:
                return f.read()
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    def write_bytes(self, data: bytes) -> int:
        """
        Записывает bytes в текущий файл на устройстве (перезаписывая его).
        """
        if len(self.segments) < 2:
            raise ValueError(
                "Target path must include storage and file name"
            )

        fd, tmp_path = tempfile.mkstemp(prefix="winmtp_write_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            uploaded = self.parent.upload_from(
                tmp_path,
                name=self.name,
                overwrite=True,
            )
            self.object_id = uploaded.object_id
            self._is_dir = False
            self.size_bytes = len(data)
            return len(data)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    def read_text(
        self,
        encoding: str = "utf-8",
        errors: str = "strict",
    ) -> str:
        """Читает файл с устройства и декодирует его в строку."""
        return self.read_bytes().decode(
            encoding=encoding,
            errors=errors,
        )

    def write_text(
        self,
        text: str,
        encoding: str = "utf-8",
        errors: str = "strict",
    ) -> int:
        """Кодирует строку и записывает её в файл на устройстве."""
        data = text.encode(encoding=encoding, errors=errors)
        return self.write_bytes(data)

    # =========================================================================
    # СЕРИАЛИЗАЦИЯ И МАГИЧЕСКИЕ МЕТОДЫ
    # =========================================================================

    def to_uri(self) -> str:
        """
        Возвращает человекочитаемый URI
        (например, 'mtp://Pixel 7/DCIM').
        """
        base = f"mtp://{self.device_name}"
        if self.segments:
            return f"{base}/{'/'.join(self.segments)}"
        return base

    @classmethod
    def from_uri(cls, uri: str, resolve: bool = True) -> "MTPPath":
        """
        Создает MTPPath из строкового URI (например, 'mtp://Pixel 7/DCIM').
        Если resolve=True — проверяет существование пути
        и разрешает ObjectID.
        """
        path = cls._parse_uri_lazy(uri)
        if resolve:
            path._resolve_item()
        return path

    def __str__(self) -> str:
        return self.to_uri()

    def __repr__(self) -> str:
        return f"MTPPath({self.to_uri()!r}, oid={self.object_id!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, MTPPath):
            return (
                self.device_id == other.device_id
                and [s.lower() for s in self.segments]
                == [s.lower() for s in other.segments]
            )
        if isinstance(other, str):
            return self.to_uri() == other
        return False

    def __hash__(self) -> int:
        return hash(
            (self.device_id, tuple(s.lower() for s in self.segments))
        )