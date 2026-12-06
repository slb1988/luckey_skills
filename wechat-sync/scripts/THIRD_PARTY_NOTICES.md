# References and third-party notices

The bundled native/libwechat_reader.dylib contains SQLCipher 4.19.0
(c4b275a47932888216bade83aff2bbc73df0ff85), including its SQLite core,
and the Zstandard 1.5.7 decoder (f8745da6ff1ad1e7bab384bd1f9d742439278e99).
Both libraries are redistributed under their BSD licenses, reproduced in
native/SQLCipher-LICENSE.txt and native/Zstandard-LICENSE.txt. SQLite itself
is public domain. Exact source archives and SHA256 digests are recorded in
native/BUILD.json and build_native.py. CommonCrypto, Security.framework and
CoreFoundation.framework are provided by macOS and are not redistributed.

The passphrase capture entry point and SQLCipher parameter conventions were
informed by TANGandXUE/wcdb-key-tool, revision
79f1b5b92e12c66aa281b4a60a3c478b5f547dfa.

Source: https://github.com/TANGandXUE/wcdb-key-tool

Upstream license follows:

MIT License

Copyright (c) 2025 CloudDreamAI / TANGandXUE

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
