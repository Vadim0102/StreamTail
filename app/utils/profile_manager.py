import copy
from app.utils import db
from app.utils.config import load_config, save_config

DEFAULT_PROFILE_NAME = "Default"


def get_active_profile_name() -> str:
    return db.get_setting("active_profile", DEFAULT_PROFILE_NAME)


def set_active_profile_name(name: str):
    db.set_setting("active_profile", name)


def get_all_profiles() -> dict:
    profiles = db.get_setting("profiles")
    if not profiles or not isinstance(profiles, dict):
        current_cfg = load_config()
        profiles = {DEFAULT_PROFILE_NAME: current_cfg}
        db.set_setting("profiles", profiles)
    return profiles


def save_profiles_dict(profiles: dict):
    db.set_setting("profiles", profiles)


def get_current_profile_config() -> dict:
    profiles = get_all_profiles()
    active = get_active_profile_name()
    if active in profiles:
        return copy.deepcopy(profiles[active])
    if DEFAULT_PROFILE_NAME in profiles:
        return copy.deepcopy(profiles[DEFAULT_PROFILE_NAME])
    return load_config()


def save_current_profile_config(config_data: dict):
    profiles = get_all_profiles()
    active = get_active_profile_name()
    profiles[active] = copy.deepcopy(config_data)
    save_profiles_dict(profiles)
    save_config(config_data)


def clone_profile(source_name: str, new_name: str) -> bool:
    profiles = get_all_profiles()
    new_name = new_name.strip()
    if source_name not in profiles or not new_name or new_name in profiles:
        return False
    profiles[new_name] = copy.deepcopy(profiles[source_name])
    save_profiles_dict(profiles)
    return True


def create_profile(name: str) -> bool:
    profiles = get_all_profiles()
    name = name.strip()
    if not name or name in profiles:
        return False
    default_cfg = copy.deepcopy(profiles.get(DEFAULT_PROFILE_NAME) or load_config())
    profiles[name] = default_cfg
    save_profiles_dict(profiles)
    return True


def rename_profile(old_name: str, new_name: str) -> bool:
    profiles = get_all_profiles()
    new_name = new_name.strip()
    if old_name not in profiles or not new_name or new_name in profiles:
        return False
    profiles[new_name] = profiles.pop(old_name)
    save_profiles_dict(profiles)
    if get_active_profile_name() == old_name:
        set_active_profile_name(new_name)
    return True


def delete_profile(name: str) -> bool:
    profiles = get_all_profiles()
    if len(profiles) <= 1 or name not in profiles:
        return False
    profiles.pop(name)
    save_profiles_dict(profiles)
    if get_active_profile_name() == name:
        set_active_profile_name(next(iter(profiles.keys())))
    return True
