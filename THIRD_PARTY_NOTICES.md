# Third-Party Notices

This repository is licensed under the GNU Affero General Public License v3.0 (`AGPL v3.0`) except where otherwise noted.

The following components remain subject to their own upstream licenses and notices:

## 1. Git submodule: `app_common`

- Path: `app_common/`
- Source: `https://github.com/OscarKing888/SuperAppCommonLib.git`
- Status: This is a separate Git repository included as a submodule.
- Notice: The root `LICENSE` file of this repository does not automatically relicense the `app_common/` submodule. Its license and copyright status must be managed in its own upstream repository.

## 2. Bundled ExifTool for Windows

- Path: `app_common/exif_io/exiftools_win/exiftool_files/`
- Included files indicate this package is assembled from upstream ExifTool, Strawberry Perl, and a launcher by Oliver Betz.
- Refer to:
  - `app_common/exif_io/exiftools_win/exiftool_files/readme_windows.txt`
  - `app_common/exif_io/exiftools_win/exiftool_files/LICENSE`
  - `app_common/exif_io/exiftools_win/exiftool_files/Licenses_Strawberry_Perl.zip`
- Notice: These bundled files keep their original upstream licenses and notices.

## 3. Bundled ExifTool for macOS

- Path: `app_common/exif_io/exiftools_mac/`
- Version: ExifTool 13.50, including the entry script and complete Perl `lib/` tree.
- Source, pinned revision, and file checksums: `app_common/exif_io/exiftools_mac/UPSTREAM.md` and `SHA256SUMS`.
- Notice: These unmodified upstream files retain their original license terms; see the bundled `LICENSE` and `README.upstream`.

## 4. Python dependencies

- Runtime dependencies are declared in `requirements.txt`.
- Each dependency remains under its own upstream license.
- When distributing binaries or source bundles, review upstream license obligations for all shipped dependencies.

## 5. NAFNet RGB denoising

- The inference architecture in `image_denoise/architecture.py` is adapted from the official [NAFNet](https://github.com/megvii-research/NAFNet) implementation; it retains the upstream MIT notice and the applicable BasicSR Apache 2.0 notice.
- The pinned NAFNet-SIDD width64 weights are downloaded separately and are not committed to Git. Their revision, SHA-256 and source are recorded in `image_denoise/models.py`.
- See [the denoising provenance notice](image_denoise/NOTICE.txt) and [upstream license texts](image_denoise/THIRD_PARTY_LICENSE.txt). Both notices are included with packaged SuperViewer resources.

## Sony ARW Creative Look decoder

SuperViewer uses [sony-arw-decoder v0.1.0](https://github.com/751K/sony-arw-decoder/releases/tag/v0.1.0)
under the MIT license. The platform wheel's distribution metadata, including its LICENSE, is collected
with the decoder. Creative Look parameters are read from the selected photographer's ARW.

## X100VI film simulation LUTs

The 20 SDR sRGB LUTs in `app_common/photo_edit/fuji_x100vi/` are derived from the
[X100VI measurements](https://github.com/pch/rawmakase/blob/057a553db802d91ef2f5214962ac3c7b1931702a/scripts/film-looks/x100vi/lattice.npz)
by RAWmakase contributors (2026). The [MIT license](app_common/photo_edit/fuji_x100vi/LICENSE-RAWmakase.txt)
and conversion notes are packaged with the LUTs. These independent approximations carry no Fujifilm endorsement.

## X-T5 film simulation LUTs

The 20 SDR sRGB LUTs in `app_common/photo_edit/fuji_xt5_dr200/` sample the
[X-T5 DR200 film models](https://github.com/voronkovsa/xt5-raf-develop/blob/85df340cbf1c4944c1a2847610b3a74ef2349cb0/models/films.f32)
fitted to camera JPEGs by voronkovsa (2026). The [MIT license](app_common/photo_edit/fuji_xt5_dr200/LICENSE-voronkovsa.txt)
and [conversion notes](app_common/photo_edit/fuji_xt5_dr200/SOURCES.md) accompany the LUTs.
