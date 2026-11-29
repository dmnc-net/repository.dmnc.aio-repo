# Upstream selection

The release build validates the actual package bytes, Kodi metadata and live upstream feeds again before publication.

| Publisher | Repository ID and observed version | Official installer and update feed |
| --- | --- | --- |
| Nokturno | `repository.nokturno` 1.1.1 | The [native catalog](https://raw.githubusercontent.com/nokturno-app/plugin.video.nokturno/main/repo/addons.xml) lists the [versioned repository ZIP](https://raw.githubusercontent.com/nokturno-app/plugin.video.nokturno/main/repo/repository.nokturno/repository.nokturno-1.1.1.zip) and provides an MD5 checksum. The [publisher](https://github.com/nokturno-app/plugin.video.nokturno) lists Kodi 20+ and testing on Kodi 21. |
| Jellyfin | `repository.jellyfin.kodi` 1.0.0 | The [official ZIP](https://kodi.jellyfin.org/repository.jellyfin.kodi.zip) contains a native repository directory. Jellyfin routes its catalog and checksum URLs to the Python 3 feed based on Kodi's User-Agent. A generic HTTP client can receive HTTP 404 from these same URLs. Build validation uses the targeted Kodi client versions and the package is downloaded unchanged. [Jellyfin Kodi docs](https://jellyfin.org/docs/general/clients/kodi/), [upstream routing explanation](https://github.com/jellyfin/jellyfin-kodi/issues/736) |
| XBMC-Kodi CZ/SK | `repository.xbmc-kodi.cz` 1.4.0 | The [publisher's Kodi 21+ selection](https://repo.xbmc-kodi.cz/) links the [Omega ZIP](https://mirror.xbmc-kodi.cz/repo/omega/repository.xbmc-kodi.cz-1.4.0.zip). It uses the [Omega native catalog](https://mirror.xbmc-kodi.cz/addons/omega/addons.xml.gz) with SHA-256 verification. The repository provides add-ons such as Sosáč and Titulky.com. |
| jurialmunkey | `repository.jurialmunkey` 3.6 | The [publisher's generic catalog](https://raw.githubusercontent.com/jurialmunkey/repository.jurialmunkey/master/repo/zips/addons.xml) advertises the [3.6 ZIP](https://raw.githubusercontent.com/jurialmunkey/repository.jurialmunkey/master/repo/zips/repository.jurialmunkey/repository.jurialmunkey-3.6.zip). Kodi 21 also matches the [Omega catalog](https://raw.githubusercontent.com/jurialmunkey/repository.jurialmunkey/master/omega/zips/addons.xml), which exposes current TMDb Helper releases. The package also declares a Piers catalog for API `21.90.901` and later. |
| peno64 | `repository.peno64` 1.5 | The [publisher](https://github.com/peno64/repository.peno64) lists its repository package in the [native catalog](https://raw.githubusercontent.com/peno64/repository.peno64/master/repo/zips/addons.xml) and offers the [versioned ZIP](https://raw.githubusercontent.com/peno64/repository.peno64/master/repo/zips/repository.peno64/repository.peno64-1.5.zip). Kodi 21 activates the generic and Matrix directories. They use native checksum URLs and expose EZ Maintenance+ among the upstream add-ons. |
| OpenSubtitles.com | `repository.opensubtitles-com` 1.2.1 | The [official site's native catalog](https://kodi.opensubtitles.com/addons.xml) lists the [versioned ZIP](https://kodi.opensubtitles.com/zips/repository.opensubtitles-com/repository.opensubtitles-com-1.2.1.zip) and `service.subtitles.opensubtitles-com`. It provides an MD5 checksum. The [upstream project](https://github.com/opensubtitles-dev/service.subtitles.opensubtitles-com) publishes the catalog and ZIP. |
| a4kSubtitles | `repository.a4ksubtitles` 1.1.1 | The [official installer](https://a4k-openproject.github.io/a4kSubtitles/packages/a4kSubtitles-repository.zip) declares a [native catalog](https://raw.githubusercontent.com/newt-sc/a4kSubtitles/master/packages/addons.xml) and [checksum](https://raw.githubusercontent.com/newt-sc/a4kSubtitles/master/packages/addons.xml.crc). The catalog provides `service.subtitles.a4ksubtitles`. |

Versions and directory compatibility reflect the upstream installer or publisher metadata. A repository's directory range does not establish playback or platform compatibility for every add-on it lists.

## Netflix exception

AIO 1.0.1 uses the original `plugin.video.netflix` ZIP from the latest stable lekma release. The ZIP manifest at release preparation declares version `2.0.6`. The build reads that manifest and verifies the asset digest when GitHub supplies one. Kodi downloads the original ZIP directly from GitHub Releases. The maintainer tested authentication and video playback with lekma `2.0.6` on Arch Linux. [Publisher's release](https://github.com/lekma/plugin.video.netflix/releases/tag/2.0.6)

The manifest requires Kodi Python 3 and Python add-on dependencies that Kodi resolves through its own repository. AIO distributes neither Netflix content nor InputStream Adaptive. [Kodi bundled add-on manifest](https://github.com/xbmc/xbmc/blob/21.3-Omega/system/addon-manifest.xml), [Kodi Omega dependencies](https://mirrors.kodi.tv/addons/omega/)

The lekma, atrHusK and CastagnaIT builds share the same add-on ID. Installations of atrHusK from AIO update to lekma through AIO under Kodi's normal update settings. An installation from a different private repository follows its own origin. A manual ZIP installation has no private origin and stays on its current version when AIO offers lekma. Kodi checks for newer official candidates first under its own update policy. Anyone choosing **Versions** to change origins should confirm the provider and back up their add-on profile. [Kodi update selection](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonRepos.cpp#L200)

If the publisher no longer has a usable direct asset, live validation fails and retains the published snapshot. The publisher's Releases page remains the manual installation alternative.

### InputStream Adaptive on Arch Linux

On an up-to-date Arch Linux system using the distribution's Kodi package, install the matching binary add-on from Extra.

```sh
sudo pacman -S kodi-addon-inputstream-adaptive
```

Restart Kodi. Under **My add-ons → VideoPlayer InputStream → InputStream Adaptive**, enable the add-on if necessary. Pacman manages the binary alongside Kodi. [Arch Linux package](https://archlinux.org/packages/extra/x86_64/kodi-addon-inputstream-adaptive/)
