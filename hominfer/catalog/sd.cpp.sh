#!/usr/bin/env bash
# stable-diffusion.cpp (leejet): sd-server built with CUDA for this GPU, in $INSTALL_DIR. Headless:
# the web UI frontend is not built, agents talk to the OpenAI-compatible API.
source "$(dirname "$0")/lib.sh"
need git cmake ninja g++ uv
cuda_toolkit
git_checkout https://github.com/leejet/stable-diffusion.cpp "$INSTALL_DIR"
cd "$INSTALL_DIR"
step "Fetching submodules (ggml, CUTLASS, webp)"
git submodule update --init --depth 1 ggml thirdparty/cutlass thirdparty/libwebp thirdparty/libwebm
ARCH="$(cuda_arch)"
step "Configuring (CUDA, sm_$ARCH)"
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DSD_CUDA=ON -DSD_SERVER_BUILD_FRONTEND=OFF \
  -DCUDAToolkit_ROOT="$CUDA_ROOT" -DCMAKE_CUDA_COMPILER="$CUDA_ROOT/bin/nvcc" \
  -DCMAKE_CUDA_ARCHITECTURES="$ARCH"
step "Building sd-server (several minutes)"
nice -n 10 cmake --build build --target sd-server
build/bin/sd-server --version
