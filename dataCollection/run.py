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
    parser.add_argument("mode", nargs="?", choices=["selfCaught", "prompted"],
                        help="Create the first session at launch. Otherwise choose the mode in the admin panel.")
    parser.add_argument("--owner", help="Administrator who owns the session created at launch.")
    args = parser.parse_args()
    if args.owner and not args.mode:
        parser.error("--owner requires a collection mode.")
    app = createApp(args.mode, config, owner=args.owner)
    uvicorn.run(
        app,
        host=config["server"]["host"],
        port=config["server"]["port"],
        ws_max_size=65536,
        access_log=False
    )
