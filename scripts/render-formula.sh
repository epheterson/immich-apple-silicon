#!/usr/bin/env bash
# Render the Homebrew formula. SINGLE SOURCE OF TRUTH used by both
# update-homebrew.yml (release) and the ci.yml formula-check job, so the formula
# is validated on every PR, not first exercised when users install it (#17,#105).
# WARNING: this is an UNQUOTED heredoc. No backticks or $( ) in the body (command
# substitution corrupts the formula); shell vars are ${VAR}, Ruby is #{...}.
# Required env: OUT SRC_URL SRC_SHA ML_URL ML_SHA REPO OWNER VERSION
# Optional: NATIVE_URL + NATIVE_SHA, NATIVE_CORE_URL + NATIVE_CORE_SHA, SERVICE_URL + SERVICE_SHA
set -euo pipefail
: "${OUT:?} ${SRC_URL:?} ${SRC_SHA:?} ${ML_URL:?} ${ML_SHA:?} ${REPO:?} ${OWNER:?} ${VERSION:?}"

# Native Swift ML engine bundle. Optional: when NATIVE_URL is unset (e.g. the CI
# formula-check job) the formula renders without it and the accelerator uses the
# Python venv. When set (release) it installs the prebuilt ad-hoc-signed bundle.
# The ML models (~740MB) are NOT fetched at install time: the accelerator
# downloads them once in the background on first native start and caches them in
# ~/.cache, so installs stay fast, upgrades don't re-download, and a flaky network
# never blocks the install (the venv covers ML until the models arrive).
NATIVE_RESOURCE=""
NATIVE_INSTALL=""
if [ -n "${NATIVE_URL:-}" ]; then
  : "${NATIVE_SHA:?}"
  NATIVE_RESOURCE="
  resource \"native_ml\" do
    url \"${NATIVE_URL}\"
    sha256 \"${NATIVE_SHA}\"
  end
"
  NATIVE_INSTALL="    resource(\"native_ml\").stage do
      (libexec/\"native-ml\").install Dir[\"*\"]
    end
"
fi

# The signed launcher the service runs (service/main.swift). Optional like the
# native bundle: without it the service runs the CLI directly, as before, and
# macOS forgets the user's network-volume Allow whenever Python is upgraded.
SERVICE_RESOURCE=""
SERVICE_INSTALL=""
SERVICE_RUN='run [bin/"immich-accelerator", "watch"]'
if [ -n "${SERVICE_URL:-}" ]; then
  : "${SERVICE_SHA:?}"
  SERVICE_RESOURCE="
  resource \"service_launcher\" do
    url \"${SERVICE_URL}\"
    sha256 \"${SERVICE_SHA}\"
  end
"
  SERVICE_INSTALL="    resource(\"service_launcher\").stage do
      libexec.install Dir[\"*\"]
    end
"
  SERVICE_RUN='run opt_libexec/"Immich Accelerator Service.app/Contents/MacOS/immich-accelerator-service"'
fi

# Immich 4.0's image library, @immich/native-core, built for macOS
# (scripts/build-native-core.sh). Optional: only Immich 4.x needs it, and the
# accelerator says how to get it when a 4.x server is installed without it.
NATIVE_CORE_RESOURCE=""
NATIVE_CORE_INSTALL=""
if [ -n "${NATIVE_CORE_URL:-}" ]; then
  : "${NATIVE_CORE_SHA:?}"
  NATIVE_CORE_RESOURCE="
  resource \"native_core\" do
    url \"${NATIVE_CORE_URL}\"
    sha256 \"${NATIVE_CORE_SHA}\"
  end
"
  NATIVE_CORE_INSTALL="    resource(\"native_core\").stage do
      (libexec/\"native-core\").install Dir[\"*\"]
    end
"
fi

cat > "$OUT" << EOF
class ImmichAccelerator < Formula
  desc "Run Immich compute natively on Apple Silicon"
  homepage "https://github.com/${REPO}"
  url "${SRC_URL}"
  sha256 "${SRC_SHA}"
  license "MIT"

  resource "ml" do
    url "${ML_URL}"
    sha256 "${ML_SHA}"
  end
${NATIVE_RESOURCE}${NATIVE_CORE_RESOURCE}${SERVICE_RESOURCE}
  depends_on macos: :sequoia
  depends_on arch: :arm64
  # node@24 is the keg-only LTS that satisfies Immich's
  # engines.node pin. The default node formula tracks
  # mainline, which is past what Immich supports.
  depends_on "node@24"
  depends_on "vips"
  depends_on "libpq"
  depends_on "python@3.13"
  # GNU gzip for gzip --rsyncable. Apple's BSD gzip does
  # not support that flag, and Immich's database-backup
  # service pipes pg_dump stdout through it.
  depends_on "gzip"

  def install
    libexec.install Dir["*"]
    resource("ml").stage do
      (libexec/"ml").install Dir["*"]
    end
${NATIVE_INSTALL}${NATIVE_CORE_INSTALL}${SERVICE_INSTALL}    # Wrapper uses the ML venv Python so the CLI inherits its
    # third-party deps (fastapi, uvicorn - required by the
    # dashboard and already pinned in ml/requirements.txt).
    # Prevents ModuleNotFoundError on fresh installs where
    # Homebrew's python3.13 has no extra packages. (Issue #17.)
    (bin/"immich-accelerator").write <<~SH
      #!/bin/bash
      VENV_PY="#{libexec}/ml/venv/bin/python3"
      if [ ! -x "\\\$VENV_PY" ]; then
        echo "immich-accelerator: ML venv missing or broken (expected: \\\$VENV_PY)." >&2
        echo "This usually means the post-install step failed during brew install/upgrade." >&2
        echo "Fix with: brew reinstall immich-accelerator" >&2
        exit 1
      fi
      # Don't write .pyc into the Cellar. Python would otherwise
      # create __pycache__ next to the installed modules; if the CLI
      # is ever run as root (sudo, or a root service) those files are
      # root-owned and break "brew cleanup". (Issue #86.)
      export PYTHONDONTWRITEBYTECODE=1
      export PYTHONPATH="#{libexec}:\\\$PYTHONPATH"
      cd "#{libexec}"
      exec "\\\$VENV_PY" -m immich_accelerator "\\\$@"
    SH
  end

  # The ML venv is built after install by scripts/build-ml-venv.sh, which
  # also fails the install loudly if the venv is missing anything (#17,
  # #105). Homebrew 7 deprecated post_install for post_install_steps; a
  # Homebrew old enough not to have it still gets post_install.
  if respond_to?(:post_install_steps)
    post_install_steps do
      run "/bin/bash",
          args:           ["{{libexec}}/scripts/build-ml-venv.sh",
                           "{{HOMEBREW_PREFIX}}/opt/python@3.13/bin/python3.13", "{{libexec}}"],
          print_stdout:   true,
          network_access: true,
          writable_paths: ["{{libexec}}/ml"]
    end
  else
    def post_install
      system "/bin/bash", libexec/"scripts/build-ml-venv.sh",
             Formula["python@3.13"].opt_bin/"python3.13", libexec
    end
  end

  def caveats
    <<~EOS
      To get started:
        immich-accelerator setup

      Homebrew 5.1.15+ silently skips untrusted taps during upgrades.
      So future releases reach you, run once:
        brew trust ${OWNER}/immich-accelerator
    EOS
  end

  service do
    ${SERVICE_RUN}
    keep_alive true
    log_path var/"log/immich-accelerator.log"
    error_log_path var/"log/immich-accelerator-error.log"
  end

  test do
    # --version exits before lazy third-party imports load, so
    # it's not enough on its own. Force-load the dashboard app
    # so we catch ModuleNotFoundError on fastapi/uvicorn at
    # brew audit / brew test time instead of in the wild.
    assert_match "immich-accelerator", shell_output("#{bin}/immich-accelerator --version")
    system "/bin/bash", libexec/"scripts/build-ml-venv.sh", "--verify",
           Formula["python@3.13"].opt_bin/"python3.13", libexec
  end
end
EOF
