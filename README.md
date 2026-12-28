# upload-tracks

This project is a replacement for [uploadflights](https://github.com/achal-shah/uploadflights).  The differences are:

- Uploads all positions of seen flights instead of the last or first.
- Bearer token based auth to the API to which the flight data is sent to.
- Use of MSAL for the auth code.

## Maintenance
We now need to install the msal package.  One problem encountered was that the pip installer tried to install the latest version of the cryptography package, which for this platform is not available, so it tried to build it from source.  This was a dead end since it needs the whole Rust toolchain.

The latest version of cryptography is not actually required - version 3.3.2 is fine and already comes with Debian/Raspberry Pi, so the installation is as follows:

```
python3 -m pip install msal --no-deps <-- ignore dependencies
python3 -m pip install PyJWT
python3 -m pip install requests <-- Already there but included here for completeness.
```
