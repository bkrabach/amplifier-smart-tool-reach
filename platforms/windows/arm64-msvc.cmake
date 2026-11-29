# BoringSSL's supported Windows ARM64 MSVC build uses its C implementation.
# The GNU-style ARM assembly requires Clang and cannot be assembled by cl.exe.
# https://boringssl.googlesource.com/boringssl/+/HEAD/infra/config/main.star
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_SYSTEM_PROCESSOR ARM64)
if(NOT EXISTS "$ENV{AMPLIFIER_REACH_ARM64_MSVC_COMPILER}")
  message(FATAL_ERROR "The native ARM64 MSVC compiler was not selected")
endif()
set(CMAKE_C_COMPILER "$ENV{AMPLIFIER_REACH_ARM64_MSVC_COMPILER}" CACHE FILEPATH "Native ARM64 MSVC" FORCE)
set(CMAKE_CXX_COMPILER "$ENV{AMPLIFIER_REACH_ARM64_MSVC_COMPILER}" CACHE FILEPATH "Native ARM64 MSVC" FORCE)
set(OPENSSL_NO_ASM ON CACHE BOOL "Use supported BoringSSL C code with ARM64 MSVC")
