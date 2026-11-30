#!/usr/bin/env python3
"""
File I/O Utilities - consolidates identical file I/O patterns with different error messages.

This module provides:
- Unified file operations with consistent error handling
- Cache file operations with automatic JSON serialization
- Timestamp file operations with text I/O
- State file operations with JSON persistence
- Directory management utilities
"""

import hashlib
import json
import os
import re
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Optional, Union
from .error_handlers import handle_file_io_errors, handle_json_errors


_WRITE_SLICE_CHARS = 1 << 24


def _rooted_parts(path, root):
    """Normalize ordinary CWD-relative paths lexically, without resolving links."""
    root, path = Path(os.path.abspath(root)), Path(os.path.abspath(path))
    try:
        return root, path.relative_to(root).parts
    except ValueError:
        raise ValueError(f"{path} is outside the trusted root {root}") from None


def _supports_rooted_fds():
    """Whether this OS supplies the complete descriptor backend."""
    names = {function.__name__ for function in os.supports_dir_fd}
    return ({'open', 'mkdir', 'stat', 'unlink', 'rmdir', 'rename', 'link', 'utime'} <= names
            and {'listdir', 'scandir'} <= {function.__name__ for function in os.supports_fd}
            and all(hasattr(os, name) for name in ('O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK', 'fchmod')))


def _directory_flags():
    return os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_CLOEXEC', 0)


def _checked_directory(path, root, create=False):
    """Static no-link checks for platforms without directory-fd operations.

    This fallback preserves portable builds and rejects existing descendant
    links/junctions. It cannot provide POSIX's concurrent ancestor-swap guarantee.
    """
    root, parts = _rooted_parts(path, root)
    if not root.exists():
        raise FileNotFoundError(str(root))
    if not root.is_dir():
        raise NotADirectoryError(str(root))
    current, expected = root, Path(os.path.realpath(root))
    for part in parts:
        current, expected = current / part, expected / part
        for after_creation in (False, True):
            if (current.is_symlink()
                    or os.path.normcase(os.path.realpath(current)) != os.path.normcase(str(expected))):
                raise OSError(f"{current} is a symbolic link or junction; refusing to traverse it")
            if after_creation or not create:
                break
            try:
                current.mkdir()
            except FileExistsError:
                pass
        if not current.exists():
            raise FileNotFoundError(str(current))
        if not current.is_dir():
            raise NotADirectoryError(str(current))
    return current


def _leaf_name(name):
    name = os.fspath(name)
    if not isinstance(name, str) or name in ('', '.', '..') or Path(name).parts != (name,):
        raise ValueError("directory operations require a single filename")
    return name


class DirectoryHandle:
    """Borrowed rooted directory: fd-backed on POSIX, checked paths otherwise.

    Use these methods, never reconstruct paths for subsequent I/O. Only the
    POSIX fd backend resists concurrent ancestor swaps. The fd is None on the
    portable backend; path is for diagnostics, not unchecked filesystem use.
    """

    def __init__(self, root, path, descriptor=None):
        self.root, self.path, self.fd = root, path, descriptor
        self.closed = False

    def _ensure_open(self):
        if self.closed:
            raise ValueError("rooted directory context is closed")

    def _operand(self, name):
        self._ensure_open()
        name = _leaf_name(name)
        if self.fd is not None:
            return name, {'dir_fd': self.fd}
        return _checked_directory(self.path, self.root) / name, {}

    def listdir(self):
        self._ensure_open()
        return os.listdir(self.fd if self.fd is not None else _checked_directory(self.path, self.root))

    def scandir(self):
        self._ensure_open()
        return os.scandir(self.fd if self.fd is not None else _checked_directory(self.path, self.root))

    def stat(self, name, *, follow_symlinks=False):
        operand, options = self._operand(name)
        return os.stat(operand, follow_symlinks=follow_symlinks, **options)

    def open(self, name, flags, mode=0o666):
        operand, options = self._operand(name)
        if self.fd is None and os.path.islink(operand):
            raise OSError(f"{operand} is a symbolic link; refusing to open it")
        return os.open(operand, flags | getattr(os, 'O_NOFOLLOW', 0), mode, **options)

    def unlink(self, name):
        operand, options = self._operand(name)
        os.unlink(operand, **options)

    def rmdir(self, name):
        operand, options = self._operand(name)
        os.rmdir(operand, **options)

    def replace(self, source, destination):
        source, _ = self._operand(source)
        destination, _ = self._operand(destination)
        if self.fd is not None:
            os.replace(source, destination, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        else:
            os.replace(source, destination)

    def link_from(self, source_directory, source, destination, *, follow_symlinks=False):
        source, source_options = source_directory._operand(source)
        destination, destination_options = self._operand(destination)
        if not follow_symlinks:
            source_mode = os.stat(source, follow_symlinks=False, **source_options).st_mode
            if not stat.S_ISREG(source_mode):
                raise OSError("hard-link source is not a regular file")
        options = {}
        if source_options:
            options['src_dir_fd'] = source_options['dir_fd']
        if destination_options:
            options['dst_dir_fd'] = destination_options['dir_fd']
        if 'link' in {function.__name__ for function in os.supports_follow_symlinks}:
            options['follow_symlinks'] = follow_symlinks
        os.link(source, destination, **options)

    def utime(self, name, *, ns, follow_symlinks=False):
        operand, options = self._operand(name)
        if not follow_symlinks and self.fd is None and os.path.islink(operand):
            raise OSError(f"{operand} is a symbolic link; refusing to update it")
        if 'utime' in {function.__name__ for function in os.supports_follow_symlinks}:
            options['follow_symlinks'] = follow_symlinks
        os.utime(operand, ns=ns, **options)


@contextmanager
def safe_directory(path, *, root, create=False):
    """Pin a directory beneath a selected root, which may itself be a symlink.

    Paths use normal CWD-relative semantics, including a selected ../site.
    POSIX descendants are opened using O_DIRECTORY|O_NOFOLLOW. Other platforms
    use static link/junction checks; concurrent swaps are protected only on POSIX.
    """
    root, parts = _rooted_parts(path, root)
    path = root.joinpath(*parts)
    if not _supports_rooted_fds():
        handle = DirectoryHandle(root, _checked_directory(path, root, create))
        try:
            yield handle
        finally:
            handle.closed = True
        return
    flags = _directory_flags()
    descriptor = os.open(root, flags)
    handle = None
    try:
        for part in parts:
            try:
                child = os.open(part, flags | os.O_NOFOLLOW, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(part, flags | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        handle = DirectoryHandle(root, path, descriptor)
        yield handle
    finally:
        if handle is not None:
            handle.closed = True
        os.close(descriptor)


@contextmanager
def _safe_parent(path, root, create=False):
    root, parts = _rooted_parts(path, root)
    if not parts:
        raise ValueError("a rooted file operation cannot replace or remove the trusted root")
    with safe_directory(root.joinpath(*parts[:-1]), root=root, create=create) as parent:
        yield parent, parts[-1]


def _track_handle(handle, parent, name):
    handle._rooted_directory = parent
    handle._rooted_name = name
    return handle


def _metadata_path(handle):
    parent = getattr(handle, '_rooted_directory', None)
    if parent is not None:
        path, _ = parent._operand(handle._rooted_name)
    else:
        path = handle.name
    if os.path.islink(path):
        raise OSError(f"{path} is a symbolic link; refusing metadata changes")
    return path


def _chmod_handle(handle, mode):
    if hasattr(os, 'fchmod'):
        os.fchmod(handle.fileno(), mode)
    else:
        os.chmod(_metadata_path(handle), mode)


def copy_metadata(source_handle, target_handle):
    """Copy mode/times after flushing, using fds where supported.

    Both handles may come from safe_read/atomic_file. The portable fallback
    checks the tracked destination parent before path-based metadata updates.
    """
    target_handle.flush()
    source = os.fstat(source_handle.fileno())
    _chmod_handle(target_handle, stat.S_IMODE(source.st_mode))
    times = (source.st_atime_ns, source.st_mtime_ns)
    if 'utime' in {function.__name__ for function in os.supports_fd}:
        os.utime(target_handle.fileno(), ns=times)
    else:
        parent = getattr(target_handle, '_rooted_directory', None)
        if parent is not None:
            parent.utime(target_handle._rooted_name, ns=times)
        else:
            os.utime(_metadata_path(target_handle), ns=times)


@contextmanager
def safe_read(path, mode="rb", *, root, encoding="utf-8"):
    """Read a regular file through rooted parents, rejecting links/special files."""
    if mode not in ("r", "rb"):
        raise ValueError("safe_read supports only 'r' and 'rb' modes")
    with _safe_parent(path, root) as (parent, name):
        if not stat.S_ISREG(parent.stat(name).st_mode):
            raise OSError(f"{path} is not a regular file")
        flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0)
        descriptor = parent.open(name, flags)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise OSError(f"{path} is not a regular file")
            # We own the fd even if TextIOWrapper construction fails.
            with os.fdopen(descriptor, mode, encoding=encoding if mode == "r" else None, closefd=False) as handle:
                yield _track_handle(handle, parent, name)
        finally:
            os.close(descriptor)


def _target_mode(parent, name, refuse_symlink):
    try:
        mode = parent.stat(name).st_mode
    except FileNotFoundError:
        return None
    if refuse_symlink and stat.S_ISLNK(mode):
        raise OSError(f"{name} is a symbolic link; refusing to replace it")
    return stat.S_IMODE(mode) if stat.S_ISREG(mode) else None


@contextmanager
def _rooted_atomic_file(path, mode, encoding, root, refuse_symlink):
    with _safe_parent(path, root, create=True) as (parent, name):
        target_mode = _target_mode(parent, name, refuse_symlink)
        temporary = None
        try:
            temporary_name = f".{name}.{uuid.uuid4().hex}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_CLOEXEC', 0)
            descriptor = parent.open(temporary_name, flags, target_mode if target_mode is not None else 0o666)
            temporary = temporary_name
            try:
                with os.fdopen(descriptor, mode, encoding=encoding if mode == "w" else None, closefd=False) as handle:
                    _track_handle(handle, parent, temporary)
                    if target_mode is not None:
                        _chmod_handle(handle, target_mode)
                    yield handle
            finally:
                os.close(descriptor)
            if refuse_symlink:
                _target_mode(parent, name, True)
            parent.replace(temporary, name)
            temporary = None  # The name no longer belongs to us after publication.
        finally:
            if temporary is not None:
                try:
                    parent.unlink(temporary)
                except FileNotFoundError:
                    pass


@contextmanager
def _child_directory(parent, name):
    parent._ensure_open()
    if parent.fd is None:
        with safe_directory(parent.path / name, root=parent.root) as child:
            yield child
        return
    descriptor = parent.open(name, _directory_flags())
    child = DirectoryHandle(parent.root, parent.path / name, descriptor)
    try:
        yield child
    finally:
        child.closed = True
        os.close(descriptor)


def _remove_directory_contents(directory):
    for name in directory.listdir():
        try:
            mode = directory.stat(name).st_mode
            if stat.S_ISDIR(mode):
                with _child_directory(directory, name) as child:
                    _remove_directory_contents(child)
                directory.rmdir(name)
            else:
                directory.unlink(name)
        except FileNotFoundError:
            continue  # A vanished child must not skip the rest of this tree.


def safe_rmtree(path, *, root, missing_ok=False):
    """Remove a descendant tree without visiting symlinks outside the selected root."""
    try:
        with _safe_parent(path, root) as (parent, name):
            _target_mode(parent, name, True)
            with _child_directory(parent, name) as directory:
                _remove_directory_contents(directory)
            parent.rmdir(name)
    except FileNotFoundError:
        if not missing_ok:
            raise


@contextmanager
def atomic_file(path, mode="w", encoding="utf-8", *, root=None, refuse_symlink=False):
    """Write a text (w) or binary (wb) replacement, publishing only on success.

    The parent directory must exist. Each writer exclusively creates its own
    temporary file beside the destination, with the normal process umask.
    Existing regular-file permissions are retained; replacing a destination
    symlink replaces the link itself and never writes through its target.
    With ``root``, safely create missing descendant parents and pin them for
    every subsequent operation. Paths retain normal filesystem semantics.
    """
    if mode not in ("w", "wb"):
        raise ValueError("atomic_file supports only 'w' and 'wb' modes")
    if root is not None:
        with _rooted_atomic_file(path, mode, encoding, root, refuse_symlink) as handle:
            yield handle
        return
    path = Path(path)
    if refuse_symlink and path.is_symlink():
        raise OSError(f"{path} is a symbolic link; refusing to replace it")
    try:
        target_mode = path.lstat().st_mode
        target_mode = stat.S_IMODE(target_mode) if stat.S_ISREG(target_mode) else None
    except FileNotFoundError:
        target_mode = None
    temporary = None
    try:
        with open(
            path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp"),
            "x" if mode == "w" else "xb", encoding=encoding if mode == "w" else None,
            opener=lambda name, flags: os.open(name, flags, target_mode if target_mode is not None else 0o666),
        ) as handle:
            temporary = Path(handle.name)
            if target_mode is not None:
                temporary.chmod(target_mode)
            yield handle
        temporary.replace(path)
        temporary = None
    finally:
        # Assigned only after exclusive creation succeeds: never remove a
        # pre-existing file if the randomly chosen name happens to collide.
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class FileIOManager:
    """Base file I/O manager with consistent error handling patterns."""
    
    def __init__(self, base_directory: str = ""):
        """Initialize with optional base directory."""
        self.base_directory = Path(base_directory) if base_directory else Path.cwd()
        self.ensure_directory_exists(self.base_directory)
    
    def ensure_directory_exists(self, directory: Union[str, Path]) -> None:
        """Ensure directory exists, creating it if necessary."""
        Path(directory).mkdir(parents=True, exist_ok=True)
    
    def get_file_path(self, filename: str) -> Path:
        """Get full file path relative to base directory."""
        return self.base_directory / filename
    
    @handle_file_io_errors("read text file", context="")
    def read_text_file(self, filename: str, encoding: str = "utf-8") -> Optional[str]:
        """
        Read text content from file with error handling.
        
        Args:
            filename: Name of file to read
            encoding: Text encoding (default: utf-8)
            
        Returns:
            str: File content or None if error
        """
        file_path = self.get_file_path(filename)
        if file_path.exists():
            with open(file_path, "r", encoding=encoding) as f:
                return f.read().strip()
        return None
    
    @handle_file_io_errors("write text file", context="")
    def write_text_file(self, filename: str, content: str, encoding: str = "utf-8") -> bool:
        """
        Write text content to file with error handling.
        
        Args:
            filename: Name of file to write
            content: Text content to write
            encoding: Text encoding (default: utf-8)
            
        Returns:
            bool: True if successful, False if error
        """
        file_path = self.get_file_path(filename)
        with open(file_path, "w", encoding=encoding) as f:
            f.write(content)
        return True
    
    @handle_file_io_errors("read JSON file", context="")
    @handle_json_errors("parse JSON", default_return=None)
    def read_json_file(self, filename: str, encoding: str = "utf-8") -> Optional[Dict[str, Any]]:
        """
        Read and parse JSON file with error handling.
        
        Args:
            filename: Name of JSON file to read
            encoding: Text encoding (default: utf-8)
            
        Returns:
            dict: Parsed JSON data or None if error
        """
        file_path = self.get_file_path(filename)
        if file_path.exists():
            with open(file_path, "r", encoding=encoding) as f:
                return json.load(f)
        return None
    
    @handle_file_io_errors("write JSON file", context="")
    def write_json_file(self, filename: str, data: Any, encoding: str = "utf-8",
                       indent: Optional[int] = 2, sort_keys: bool = False) -> bool:
        """
        Write data to JSON file with error handling.
        
        Args:
            filename: Name of JSON file to write
            data: Data to serialize as JSON
            encoding: Text encoding (default: utf-8)
            indent: JSON indentation (default: 2; None writes compact JSON)
            sort_keys: Whether to sort object keys for deterministic output
            
        Returns:
            bool: True if successful, False if error
        """
        file_path = self.get_file_path(filename)
        # json.dumps (one-shot) without indent runs CPython's C encoder;
        # json.dump always falls back to the pure-Python encoder, which
        # took ~35s for the ~1GB uptime cache. Serializing before opening
        # the temp file also leaves no partial file on failure.
        serialized = json.dumps(data, indent=indent, sort_keys=sort_keys,
                                separators=(",", ":") if indent is None else None)
        with atomic_file(file_path, encoding=encoding) as f:
            # Slices keep the encoded copy small (the uptime cache is ~240MB)
            for start in range(0, len(serialized), _WRITE_SLICE_CHARS):
                f.write(serialized[start:start + _WRITE_SLICE_CHARS])
        return True
    

class CacheManager(FileIOManager):
    """Cache file operations with automatic JSON serialization."""
    
    def __init__(self, cache_directory: str):
        """Initialize with cache directory."""
        super().__init__(cache_directory)
    
    def save_cache(self, cache_key: str, data: Any) -> bool:
        """
        Save data to cache file.
        
        Args:
            cache_key: Cache identifier (e.g., 'onionoo_details')
            data: Data to cache (will be JSON serialized)
            
        Returns:
            bool: True if successful, False if error
        """
        # Compact output: caches are machine-read only, and the indented
        # form was ~4.5x larger (1.1GB vs 240MB for uptime) to write and load.
        return self.write_json_file(f"{cache_key}.json", data, indent=None, sort_keys=True)
    
    def load_cache(self, cache_key: str) -> Optional[Dict[str, Any]]:
        """
        Load data from cache file.
        
        Args:
            cache_key: Cache identifier (e.g., 'onionoo_details')
            
        Returns:
            dict: Cached data or None if not available
        """
        return self.read_json_file(f"{cache_key}.json")
    
    def get_cache_age(self, cache_key: str) -> Optional[float]:
        """
        Get cache file age in seconds.
        
        Returns:
            float: Age in seconds or None if file doesn't exist
        """
        file_path = self.get_file_path(f"{cache_key}.json")
        
        if file_path.exists():
            return time.time() - file_path.stat().st_mtime
        return None


class TimestampManager(FileIOManager):
    """Timestamp file operations for conditional requests."""
    
    def __init__(self, timestamp_directory: str):
        """Initialize with timestamp directory."""
        super().__init__(timestamp_directory)
    
    def write_timestamp(self, api_name: str, timestamp_str: str) -> bool:
        """
        Store timestamp for conditional requests.
        
        Args:
            api_name: Name of the API
            timestamp_str: Formatted timestamp string
            
        Returns:
            bool: True if successful, False if error
        """
        return self.write_text_file(f"{api_name}_timestamp.txt", timestamp_str)
    
    def read_timestamp(self, api_name: str) -> Optional[str]:
        """
        Read stored timestamp for conditional requests.
        
        Args:
            api_name: Name of the API
            
        Returns:
            str: Timestamp string or None if not available
        """
        return self.read_text_file(f"{api_name}_timestamp.txt")


# Convenience functions for backward compatibility
def create_cache_manager(cache_directory: str) -> CacheManager:
    """Create a new cache manager instance."""
    return CacheManager(cache_directory)


def create_timestamp_manager(timestamp_directory: str) -> TimestampManager:
    """Create a new timestamp manager instance."""
    return TimestampManager(timestamp_directory)


def sanitize_path_component(value: str) -> str:
    """Sanitize a string for safe use as a filesystem path component.

    Guards against directory traversal, path injection, and OS-specific edge cases:
    - Strips Windows drive prefixes (e.g. "C:") and backslashes
    - Removes control characters and null bytes
    - Replaces characters outside a safe whitelist with underscores
    - Trims leading/trailing dots and underscores to avoid "." / ".." results
    - Returns "_" if the result is empty or still equals "." / ".."
    - Appends a short hash suffix when normalization changes the value, preventing
      distinct raw inputs (e.g. "A B", "A/B", "A_B") from colliding on disk
    - Truncates to 255 characters (common filesystem limit)
    """
    raw_value = str(value)
    # Strip Windows drive letter prefix (e.g. "C:", "D:")
    if len(value) >= 2 and value[1] == ':' and value[0].isalpha():
        value = value[2:]
    # Remove backslashes, forward slashes, null bytes, and control characters
    value = value.replace('\\', '_').replace('/', '_').replace('\x00', '')
    value = re.sub(r'[\x00-\x1f\x7f]', '', value)
    # Remove traversal sequences
    value = value.replace('..', '')
    # Replace any character not in safe whitelist (letters, digits, hyphen, underscore, dot)
    value = re.sub(r'[^A-Za-z0-9_.\-]', '_', value)
    # Trim leading/trailing dots and underscores
    value = value.strip('._')
    # Keep room for deterministic suffix when normalization changes value
    value = value[:240]
    # Final safety: reject empty or traversal-like results
    if not value or value in ('.', '..'):
        value = '_'
    # Prevent collisions when different raw inputs normalize to the same component
    if value != raw_value:
        suffix = hashlib.sha1(raw_value.encode("utf-8")).hexdigest()[:10]
        value = f"{value}-{suffix}"
    return value[:255]


# Factory function for unified file I/O operations
