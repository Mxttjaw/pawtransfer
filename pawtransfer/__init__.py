try:   # HTTPS checked by Windows itself: its certificate store and proxy settings
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

__version__ = "1.0.0"
REPO = "Mxttjaw/pawtransfer"   # set by tools/publish.ps1 to the GitHub repository with the releases
