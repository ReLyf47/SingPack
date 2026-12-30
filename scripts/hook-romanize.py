"""Ship the offline reading dictionaries and their license notices on both platforms."""
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

datas = collect_data_files("sen_romanizer") + collect_data_files("uroman", includes=["data/*"])
for package in ("sen-romanizer", "uroman", "regex"):
    datas += copy_metadata(package)
