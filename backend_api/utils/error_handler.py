"""
Error Handling Utilities

Provides safe error handling that doesn't leak sensitive information.
"""
import logging
import re
from typing import Tuple

logger = logging.getLogger(__name__)

# Patterns that indicate sensitive information
SENSITIVE_PATTERNS = [
    r'/Users/[^/]+',         # macOS user paths
    r'/home/[^/]+',          # Linux user paths
    r'C:\\Users\\[^\\]+',    # Windows user paths
    r'/var/[^\s]+',          # System paths
    r'line \d+',             # Line numbers in stack traces
    r'File "[^"]+"',         # File paths in stack traces
    r'Traceback \(most recent call last\)', # Stack trace header
    r'at 0x[0-9a-fA-F]+',    # Memory addresses
    r'password[=:][^\s]+',   # Passwords
    r'key[=:][^\s]+',        # API keys
    r'secret[=:][^\s]+',     # Secrets
    r'token[=:][^\s]+',      # Tokens
]


def user_facing_tweet_error(error_msg: str) -> str:
    """
    Map a raw tweet-collection exception message to an actionable,
    user-facing error string.

    The mapping is intentionally ordered from most-specific to least-specific
    so the first match wins.

    Args:
        error_msg: The str(exception) from a failed collection attempt.

    Returns:
        A human-readable error message safe to show in the UI.
    """
    if 'TWITTERAPIIO_KEY' in error_msg:
        return 'Twitter API key is missing or invalid. Check TWITTERAPIIO_KEY in your .env file.'
    if '401' in error_msg or 'Unauthorized' in error_msg:
        return 'Twitter API authentication failed. Your API key may be invalid or expired.'
    if '403' in error_msg or 'Forbidden' in error_msg:
        return 'Twitter API access forbidden. Check your API key permissions.'
    if '429' in error_msg or 'rate' in error_msg.lower():
        return 'Twitter API rate limit exceeded. Wait a few minutes and try again.'
    return f'Tweet collection failed: {error_msg}'


def user_facing_damage_error(error_msg: str) -> str:
    """Map DAT/NOAA failures to concise, actionable UI messages."""
    lower = (error_msg or '').lower()
    if 'no executed domain' in lower:
        return 'Execute a project domain before syncing NOAA damage data.'
    if 'cancel' in lower:
        return 'NOAA damage sync was cancelled. The previous snapshot is unchanged.'
    if '429' in lower or 'rate limit' in lower:
        return 'NOAA DAT is rate-limiting requests. The previous snapshot is unchanged; try again shortly.'
    if any(token in lower for token in ('timed out', 'timeout', 'connection', 'unavailable', '502', '503', '504')):
        return 'NOAA DAT is temporarily unavailable. The previous snapshot is unchanged; try again later.'
    if 'does not overlap' in lower:
        return 'The requested dates do not overlap this project event window.'
    return 'NOAA damage sync failed. The previous snapshot is unchanged.'


def sanitize_error_message(error: Exception) -> str:
    """
    Convert an exception to a user-safe error message.
    Removes sensitive information like file paths, line numbers, etc.
    
    Args:
        error: The exception to sanitize
        
    Returns:
        A safe error message string
    """
    error_str = str(error)
    
    # Check for known safe error types
    from backend_api.utils.project_config import SecurityError
    if isinstance(error, SecurityError):
        return error_str  # Security errors are already safe
    
    # Remove sensitive patterns
    sanitized = error_str
    for pattern in SENSITIVE_PATTERNS:
        sanitized = re.sub(pattern, '[redacted]', sanitized, flags=re.IGNORECASE)
    
    # Truncate overly long messages
    if len(sanitized) > 500:
        sanitized = sanitized[:500] + '...'
    
    # If the message looks like it contains a stack trace, simplify it
    if 'Traceback' in error_str or 'File "' in error_str:
        # Extract just the error type and final message
        lines = error_str.strip().split('\n')
        if lines:
            # Usually the last line is the actual error
            sanitized = lines[-1] if len(lines[-1]) < 200 else "An internal error occurred"
            # Re-sanitize the final message
            for pattern in SENSITIVE_PATTERNS:
                sanitized = re.sub(pattern, '[redacted]', sanitized, flags=re.IGNORECASE)
    
    return sanitized


def safe_error_response(error: Exception, default_message: str = "An error occurred") -> Tuple[dict, int]:
    """
    Create a safe error response for API endpoints.
    
    Args:
        error: The exception that occurred
        default_message: Default message if sanitization removes everything
        
    Returns:
        Tuple of (response_dict, status_code)
    """
    from backend_api.utils.project_config import SecurityError
    from backend_api.services.control_store import ControlError
    if isinstance(error, ControlError):
        return {'success': False, 'error': str(error), **error.details}, error.status
    
    # Log the full error for debugging (server-side only)
    logger.error(f"Error: {type(error).__name__}: {error}")
    
    # Determine status code
    # First check for Werkzeug HTTP exceptions (BadRequest, NotFound, etc.)
    try:
        from werkzeug.exceptions import HTTPException
        if isinstance(error, HTTPException):
            status_code = error.code
        elif isinstance(error, SecurityError):
            status_code = 400
        elif isinstance(error, FileNotFoundError):
            status_code = 404
        elif isinstance(error, PermissionError):
            status_code = 403
        elif isinstance(error, ValueError):
            status_code = 400
        else:
            status_code = 500
    except ImportError:
        # Fallback if werkzeug isn't available
        if isinstance(error, SecurityError):
            status_code = 400
        elif isinstance(error, FileNotFoundError):
            status_code = 404
        elif isinstance(error, PermissionError):
            status_code = 403
        elif isinstance(error, ValueError):
            status_code = 400
        else:
            status_code = 500
    
    # Sanitize the message
    safe_message = sanitize_error_message(error)
    
    # Use default message if sanitization results in empty or generic message
    if not safe_message or safe_message == '[redacted]':
        safe_message = default_message
    
    return {
        'success': False,
        'error': safe_message
    }, status_code


def handle_api_error(error: Exception, operation: str = "operation") -> Tuple[dict, int]:
    """
    Standard API error handler with logging and safe response.
    
    Args:
        error: The exception that occurred
        operation: Description of what operation failed
        
    Returns:
        Tuple of (response_dict, status_code)
    """
    logger.error(f"Error in {operation}: {type(error).__name__}: {error}")
    return safe_error_response(error, f"Failed to {operation}")
