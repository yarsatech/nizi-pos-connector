# Security

## Reporting a vulnerability

Report vulnerabilities privately through this repository's **Security → Report a vulnerability** form. Do not open a public issue.

## Security model

- **Local only:** the service listens on `127.0.0.1:9121` and accepts only loopback `Host` headers.
- **Authentication:** every REST and Socket.IO request requires the installation's API key, compared in constant time. The key is generated randomly on first launch and stored encrypted (Windows DPAPI; POSIX mode `0600`). Repeated failed attempts are throttled.
- **Browser access:** cross-origin requests are limited to the configured allowlist and the browser extension. The dashboard loads no third-party scripts.
- **Device commands:** commands are validated before reaching the device; maintenance operations such as reset, format and PIN changes are not available through the network API.
- **Updates:** update archives are downloaded over HTTPS and installed only when their SHA-256 digest matches the release manifest. An interrupted update restores the previous version.
- **Installation:** on Windows the application is installed to Program Files with administrator rights, and standard users cannot modify it.
- **Payments (browser extension):** a payment result is shown only when it matches the QR code currently displayed, and only once.
