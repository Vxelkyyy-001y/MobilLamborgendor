# New GitHub repository setup — VoxelLive 3.3.1

This ZIP is the full repository root. After extraction, upload the contents of this folder to the root of a new **Private** repository.

## Required root entries

- `.github/workflows/android.yml`
- `app/`
- `bridge/`
- `tests/`
- `build.gradle.kts`
- `settings.gradle.kts`
- `gradle.properties`
- `README.md`

Do not upload the enclosing `VoxelLive-Independent-3.3.1-Complete-Repo` folder as a nested directory. Upload the items inside it so `settings.gradle.kts` is at the repository root.

## If GitHub's browser uploader skips `.github`

Use **Add file → Create new file** and set the path to:

`.github/workflows/android.yml`

Then paste the contents of the same-named file in this ZIP and commit it.

## Run the build

Open **Actions → Build VoxelLive 3.3.1 APK and Windows Bridge → Run workflow**.

Expected artifacts after successful jobs:

- `VoxelLive-Independent-3.3.1-APK`
- `VoxelLive-Independent-3.3.1-Windows-Bridge`

## Toolchain choice

- Android Gradle Plugin: 8.5.2
- Gradle: 8.7
- Kotlin Gradle Plugin: 2.0.21
- Chaquopy: 17.0.0
- Python Android build: 3.14
- Android compile/target SDK: 34

Chaquopy 17.0.0 supports Python 3.14 and AGP 8.1–8.5. Kotlin 2.0.20/2.0.21 supports AGP through 8.5 and Gradle through 8.8. AGP 8.5 requires Gradle 8.7. The versions are pinned together to avoid the previously observed Chaquopy plugin marker resolution problem and avoid mixing incompatible toolchain generations.

## Important

The supplied runtime payload includes compiled legacy backend code (`server.pyc`) and precompiled dependency assets from the source archive. Keep this repository Private unless you have confirmed you have redistribution rights for every included component. Do not commit API keys, passwords, or pairing tokens.

The workflow can validate Python tests and produce an APK/EXE if external dependencies resolve, but no cloud build can be truthfully called green until the new repository's Actions run completes.
