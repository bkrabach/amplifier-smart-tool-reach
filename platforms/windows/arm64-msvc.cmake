# BoringSSL's supported Windows ARM64 MSVC build uses its C implementation.
# The GNU-style ARM assembly requires Clang and cannot be assembled by cl.exe.
# https://boringssl.googlesource.com/boringssl/+/HEAD/infra/config/main.star
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_SYSTEM_PROCESSOR ARM64)
set(OPENSSL_NO_ASM ON CACHE BOOL "Use supported BoringSSL C code with ARM64 MSVC")
