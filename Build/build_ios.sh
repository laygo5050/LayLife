#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

log_dir="$root/build-output/logs"
derived_data="$root/build-output/DerivedData"
release_dir="$root/release"
project=ios/LayLife.xcodeproj
scheme=LayLife
bundle_id=app.laylife.journal
food_api_base_url="${LAYLIFE_FOOD_API_BASE_URL:-}"
mkdir -p "$log_dir" "$release_dir"

die() {
  printf 'Error: %s\n' "$*" >&2
  exit 1
}

for tool in xcodebuild swift xcrun python3 ditto zip unzip shasum; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done

xcodebuild -version 2>&1 | tee "$log_dir/xcode_version.txt"
ios_sdk="$(xcrun --sdk iphoneos --show-sdk-version)"
[[ "${ios_sdk%%.*}" -ge 26 ]] || die "The iOS 26 SDK or newer is required for Liquid Glass"
export LAYLIFE_API_VERIFICATION_REPORT="$root/reports/phase-two-api.json"
[[ -s "$LAYLIFE_API_VERIFICATION_REPORT" ]] || die "The API verification snapshot is missing"
swift test --package-path ios 2>&1 | tee "$log_dir/swift_test.log"

simulator="$(xcrun simctl list devices available -j | python3 -c '
import json
import sys

phones = []
for runtime, devices in json.load(sys.stdin)["devices"].items():
    if ".iOS-" not in runtime:
        continue
    version = tuple(int(part) for part in runtime.split(".iOS-", 1)[1].split("-"))
    for device in devices:
        if device.get("isAvailable") and device["name"].startswith("iPhone"):
            phones.append((version, device["name"], device["udid"]))
if phones:
    print(max(phones)[2])
')"
destination="generic/platform=iOS Simulator"
if [[ -n "$simulator" ]]; then
  destination="platform=iOS Simulator,id=$simulator"
elif [[ "${GITHUB_ACTIONS:-false}" == true ]]; then
  die "The runner has no available iPhone simulator"
fi

xcodebuild build \
  -project "$project" -scheme "$scheme" -configuration Debug \
  -sdk iphonesimulator -destination "$destination" -derivedDataPath "$derived_data" \
  ARCHS="$(uname -m)" ONLY_ACTIVE_ARCH=YES CODE_SIGNING_ALLOWED=NO \
  LAYLIFE_FOOD_API_BASE_URL="$food_api_base_url" \
  2>&1 | tee "$log_dir/xcodebuild_debug.log"

if [[ -n "$simulator" ]]; then
  {
    xcrun simctl bootstatus "$simulator" -b
    xcrun simctl install "$simulator" "$derived_data/Build/Products/Debug-iphonesimulator/LayLife.app"
    xcrun simctl launch --terminate-running-process "$simulator" "$bundle_id"
    sleep 2
    xcrun simctl io "$simulator" screenshot "$log_dir/journal.png"
    xcrun simctl launch --terminate-running-process "$simulator" "$bundle_id" --preview-food-camera
    sleep 2
    xcrun simctl io "$simulator" screenshot "$log_dir/camera-preview.png"
  } 2>&1 | tee "$log_dir/simulator_smoke.log"
else
  printf 'No available iPhone simulator. Debug compilation verified.\n' | tee "$log_dir/simulator_smoke.log"
fi

xcodebuild build \
  -project "$project" -scheme "$scheme" -configuration Release \
  -sdk iphoneos -destination "generic/platform=iOS" -derivedDataPath "$derived_data" \
  CODE_SIGNING_ALLOWED=NO LAYLIFE_FOOD_API_BASE_URL="$food_api_base_url" \
  2>&1 | tee "$log_dir/xcodebuild_release.log"

app="$derived_data/Build/Products/Release-iphoneos/LayLife.app"
[[ -f "$app/Info.plist" && -x "$app/LayLife" ]] || die "Release app is incomplete: $app"
[[ -s "$app/food-catalog.json" ]] || die "Release app is missing the offline food catalog"

staging="$(mktemp -d "$release_dir/.ipa.XXXXXX")"
trap 'rm -rf -- "$staging"' EXIT
mkdir -p "$staging/Payload"
ditto "$app" "$staging/Payload/LayLife.app"
(
  cd "$staging"
  COPYFILE_DISABLE=1 zip -qry LayLife-unsigned.ipa Payload
  unzip -tq LayLife-unsigned.ipa
  shasum -a 256 LayLife-unsigned.ipa | tee LayLife-unsigned.ipa.sha256
  shasum -a 256 -c LayLife-unsigned.ipa.sha256
)
mv -f "$staging/LayLife-unsigned.ipa" "$release_dir/LayLife-unsigned.ipa"
mv -f "$staging/LayLife-unsigned.ipa.sha256" "$release_dir/LayLife-unsigned.ipa.sha256"
printf 'Wrote %s\n' "$release_dir/LayLife-unsigned.ipa"
