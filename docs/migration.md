# Migrate from legacy DMNC AIO

The Kodi add-on ID remains `repository.dmnc.aio-repo`. The original 18/19 release used a static list of upstream feeds and did not include the new AIO self-update catalog. Its installed version can also be higher than the new bootstrap's `0.0.1`. Use a one-time migration once the new production distribution is available. [Legacy implementation discussion](https://github.com/dmnc-net/repository.dmnc.aio-repo/issues/2)

1. In Kodi's add-on browser, open **My add-ons → Add-on repository** and uninstall the legacy DMNC AIO entry only. Leave any separately installed repositories and add-ons in place.
2. Download the current [bootstrap ZIP](https://git.io/aiorepo) and follow the [installation steps](../README.md#install).
3. Confirm DMNC AIO has updated to `1.0.0` or a newer published version. Earlier repositories installed separately remain available under their own names.

The AIO ZIP contains its repository manifest and makes no changes to other add-ons' settings. If Kodi offers to remove associated user data during uninstallation, keep it if you want to retain any legacy AIO data.
