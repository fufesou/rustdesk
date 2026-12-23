# Sourced from the Windows receiver build step, inside the pinned app checkout.
set -euo pipefail
test "$SOURCE_MOTION" = true
test "$RUNNER_ARCH" = X64
test "$COMPARE_MOTION" = false
test "$PROFILE_MOTION" = false
test "$(git rev-parse HEAD)" = 0f52884c2675cb8c0e5ac6c750c12ce139150c9a
save_receiver() {
  local key="$1" tree="$2" folder="target/policy-$1"
  test "$(git write-tree)" = "$tree"
  mkdir "$folder"
  cp target/release/{rustdesk.exe,sciter.dll} "$folder/"
  echo "WIN verified policy=$key tree=$tree binary=$(sha256sum "$folder/rustdesk.exe" | cut -d' ' -f1)"
  echo "POLICY_${key}=$(cygpath -w "$PWD/$folder/rustdesk.exe")" >> "$GITHUB_ENV"
}
if [[ "$SLOW_POLICY" == true ]]; then
  test "$TRACE_REPLAY" = false
  test "$POLICY_TRIAL" = false
  declare -A measured=(
    [A]=23da5e5eb85308141c6fe6ae9425b068f00a66f8
    [B]=2e224511ee69ed86679d39d4600a72306e985703
    [C]=2e28860351a225bc65432487974bf3876e912c89
    [D]=8ba1c14fb8208bb0e662b8f95b486ff1bec03280
  )
  total=4
else
  test "$TRACE_REPLAY" = true
  save_receiver M 5851abd466c1bb5372b0e91ff300ec1eb1048ba6
  total=5
fi
while read -r key patch tree; do
  git -C .. show "HEAD:e2e/win-$patch.patch" | git apply --index -
  if [[ "$SLOW_POLICY" == true ]]; then
    if [[ "$key" == A ]]; then
      test "$(git write-tree)" = "$tree"
      git -C .. show HEAD:e2e/win-slow.patch | git apply --index -
    fi
    tree="${measured[$key]}"
  fi
  test "$(git write-tree)" = "$tree"
  git diff --exit-code -- src/server/connection.rs src/server/connection/windows_mouse.rs
  build_receiver
  save_receiver "$key" "$tree"
done <<'POLICIES'
A candidate ce81d068897cb35eac7eaa8187b58ac2e35f32fd
B b a8369d0fda72d9f6ebf9dcdfc494313f1123358d
C c 38848320235f01a1d87e8c8179308282f7f6e497
D d 92e75294b97110cde87a7ec5314dd0d94b0f9b63
POLICIES
test "$(sha256sum target/policy-*/rustdesk.exe | cut -d' ' -f1 | sort -u | wc -l)" = "$total"
