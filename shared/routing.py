import zlib


def choose(config, user):
    if config["candidate"] and zlib.crc32(str(user).encode()) % 100 < config["percent"]:
        return config["candidate"]
    return config["baseline"]
