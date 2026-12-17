# Managed by Ansible (preview-infra). Runner image `ci-x86`: GitHub's runner
# plus what x86 desktop (Tauri: Linux and the Windows installer) and Android
# builds need, so nothing is installed on the host. Built there by the
# github_runner role, and again by the daily update when the base changes.
#
# Building it accepts the Android SDK licenses
# (https://developer.android.com/studio/terms), for whoever sets
# `image: ci-x86` on a runner (README, An x86 runner with toolchains).
ARG BASE_IMAGE=ghcr.io/actions/actions-runner:latest
FROM ${BASE_IMAGE}

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
USER root

# The pinned binaries below, the Android NDK's host tools and the Windows
# cross-build are x86-64 only.
RUN [ "$(dpkg --print-architecture)" = amd64 ] \
      || { echo "ci-x86 builds on an x86-64 host only" >&2; exit 1; }

# Tauri's Linux packages, then NSIS and LLVM for the Windows installer
# (cargo-xwin), then the JDK for Gradle.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
      build-essential ca-certificates curl file git jq pkg-config unzip xz-utils zip \
      libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libssl-dev libxdo-dev xdg-utils \
      nsis clang lld llvm \
      openjdk-21-jdk-headless \
    && rm -rf /var/lib/apt/lists/*

ARG NODE_VERSION=24.24.0
ARG NODE_SHA256=e18f625c59096773a08eabc889e41a9b44a265478ca3ad36441b66f8216dde17
RUN curl -fsSL --retry 3 -o /tmp/node.tar.xz \
      "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
    && echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - \
    && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 --no-same-owner \
    && rm /tmp/node.tar.xz

# The GitHub CLI, which release jobs call and GitHub's own images have.
ARG GH_VERSION=2.108.0
ARG GH_SHA256=76a64c047e63e296c7dc193ec56918dd852b6da8f1dbeeab5e60eb1faed01b7f
RUN curl -fsSL --retry 3 -o /tmp/gh.deb \
      "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.deb" \
    && echo "${GH_SHA256}  /tmp/gh.deb" | sha256sum -c - \
    && dpkg -i /tmp/gh.deb \
    && rm /tmp/gh.deb

ARG CARGO_XWIN_VERSION=0.25.0
ARG CARGO_XWIN_SHA256=0f09f9df77889309550cf868f38172b3adc103f6509078c1130c145fc3016a85
RUN curl -fsSL --retry 3 -o /tmp/cargo-xwin.tar.gz \
      "https://github.com/rust-cross/cargo-xwin/releases/download/v${CARGO_XWIN_VERSION}/cargo-xwin-v${CARGO_XWIN_VERSION}.x86_64-unknown-linux-musl.tar.gz" \
    && echo "${CARGO_XWIN_SHA256}  /tmp/cargo-xwin.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/cargo-xwin.tar.gz -C /usr/local/bin --no-same-owner cargo-xwin \
    && rm /tmp/cargo-xwin.tar.gz

# The same variables as on GitHub's images. The SDK belongs to the runner
# user: Gradle and the jobs may add packages to it, gone with the container.
ENV JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 \
    JAVA_HOME_21_X64=/usr/lib/jvm/java-21-openjdk-amd64 \
    ANDROID_HOME=/opt/android-sdk \
    ANDROID_SDK_ROOT=/opt/android-sdk
RUN install -d -o runner -g runner "${ANDROID_HOME}"

USER runner

# Google publishes a SHA-1 for this file; sdkmanager checks what it downloads.
ARG ANDROID_TOOLS_VERSION=17093898
ARG ANDROID_TOOLS_SHA1=004febf4fc1c08a429c3a8bb9811ce5b48c69652
ARG ANDROID_PLATFORM=android-37.0
ARG ANDROID_BUILD_TOOLS=36.0.0
ARG ANDROID_NDK=27.3.13750724
RUN curl -fsSL --retry 3 -o /tmp/tools.zip \
      "https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_TOOLS_VERSION}_latest.zip" \
    && echo "${ANDROID_TOOLS_SHA1}  /tmp/tools.zip" | sha1sum -c - \
    && mkdir "${ANDROID_HOME}/cmdline-tools" \
    && unzip -q /tmp/tools.zip -d "${ANDROID_HOME}/cmdline-tools" \
    && mv "${ANDROID_HOME}/cmdline-tools/cmdline-tools" "${ANDROID_HOME}/cmdline-tools/latest" \
    && rm /tmp/tools.zip \
    && sdkmanager="${ANDROID_HOME}/cmdline-tools/latest/bin/sdkmanager" \
    && { yes || true; } | "${sdkmanager}" --licenses >/dev/null \
    && "${sdkmanager}" --install platform-tools "platforms;${ANDROID_PLATFORM}" \
      "build-tools;${ANDROID_BUILD_TOOLS}" "ndk;${ANDROID_NDK}" >/dev/null

# Rust in the runner user's home, where dtolnay/rust-toolchain looks for it.
ARG RUSTUP_VERSION=1.29.4
ARG RUSTUP_SHA256=dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13
RUN curl -fsSL --retry 3 -o /tmp/rustup-init \
      "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/x86_64-unknown-linux-gnu/rustup-init" \
    && echo "${RUSTUP_SHA256}  /tmp/rustup-init" | sha256sum -c - \
    && chmod +x /tmp/rustup-init \
    && /tmp/rustup-init -y --no-modify-path --profile minimal --default-toolchain stable \
      --component rustfmt --component clippy \
      --target x86_64-pc-windows-msvc --target aarch64-linux-android \
    && rm /tmp/rustup-init

# AppImage tools cannot mount themselves in a container (no FUSE).
ENV PATH=/home/runner/.cargo/bin:${ANDROID_HOME}/platform-tools:${PATH} \
    APPIMAGE_EXTRACT_AND_RUN=1
