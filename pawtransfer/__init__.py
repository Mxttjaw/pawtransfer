"""PawTransfer."""
import ssl

try:   # internet calls (GitHub) are checked by Windows itself: its certificate store and proxy settings.
    import truststore   # NOT injected globally: the iPhone connection must keep the plain ssl module
    HTTPS = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
    HTTPS = ssl.create_default_context()

__version__ = "1.0.2"
REPO = "Mxttjaw/pawtransfer"   # set by tools/publish.ps1 to the GitHub repository with the releases
