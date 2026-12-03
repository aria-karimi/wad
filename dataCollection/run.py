import argparse
import tomllib
from pathlib import Path
import uvicorn
from .server import createApp

configPath = Path(__file__).with_name("config.toml")

with configPath.open("rb") as file:
    config = tomllib.load(file)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="WAD Data Collection")
    parser.add_argument("mode", choices=["selfCaught", "prompted"])
    args = parser.parse_args()
    app = createApp(args.mode, config)
    uvicorn.run(
        app,
        host=config["server"]["host"],
        port=config["server"]["port"],
        ws_max_size=65536,
        access_log=False
    )