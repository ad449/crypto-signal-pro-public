"""Auto-select talib or shim."""
try:
    import talib
except ImportError:
    import talib_shim as talib
