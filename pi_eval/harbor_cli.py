"""Run the installed Harbor CLI with telemetry and implicit dotenv disabled."""

import os


def main() -> None:
    os.environ.update(HARBOR_TELEMETRY="0", PYTHON_DOTENV_DISABLED="1",
                      LITELLM_OFFLINE_MODE="True", LITELLM_LOCAL_MODEL_COST_MAP="True")
    from harbor.cli.main import app

    app(prog_name="harbor")


if __name__ == "__main__":
    main()
