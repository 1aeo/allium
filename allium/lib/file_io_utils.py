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


@contextmanager
def atomic_file(path, mode="w", encoding="utf-8"):
    """Write a text (w) or binary (wb) replacement, publishing only on success.

    The parent directory must exist. Each writer exclusively creates its own
    temporary file beside the destination, with the normal process umask.
    Existing regular-file permissions are retained; replacing a destination
    symlink replaces the link itself and never writes through its target.
    """
    if mode not in ("w", "wb"):
        raise ValueError("atomic_file supports only 'w' and 'wb' modes")
    path = Path(path)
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
