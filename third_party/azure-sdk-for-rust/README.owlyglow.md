# Azure SDK for Rust (embedded)

This directory holds the parts of the Azure SDK for Rust that `libs/remote_storage`
uses to talk to Azure Blob Storage, OwlyGlow's production storage.

## Origin

- Repository: <https://github.com/neondatabase/azure-sdk-for-rust>, branch `neon`
- Commit: `39ab8c6f3533c0350487a20b7c720478a4bade73`, the commit Neon (and OwlyGlow until now) used as a
  git dependency
- That branch is a fork of the legacy (pre-1.0) SDK, which Microsoft no longer
  maintains. The official 1.x SDK (`azure_storage_blob`) is not usable yet: no
  stable delimiter listing and no Shared Key authentication before 1.2.
- License: MIT (`LICENSE`, `NOTICE.txt`)

## Contents

Only these crates are kept:

- `sdk/core` (`azure_core`), `sdk/identity` (`azure_identity`),
  `sdk/storage` (`azure_storage`), `sdk/storage_blobs` (`azure_storage_blobs`)
- `services/svc/blobstorage` (`azure_svc_blobstorage`), with only the
  `package-2021-12` API version (the default one)
- `eng/test/mock_transport` and the one recorded transaction in `test/transactions`
  that the kept crates' tests replay

The directory is a Cargo workspace of its own, excluded from the OwlyGlow
workspace: the code keeps its 2021 edition, its compiler warnings are silenced
(`[workspace.lints]`) and `rustfmt.toml` keeps `cargo fmt --all` from
reformatting it.

## OwlyGlow changes

- `quick-xml` 0.31 -> 0.41 (RUSTSEC-2026-0194, RUSTSEC-2026-0195). No code change
  was needed.
- `http-types` (unmaintained, RUSTSEC-2026-0174) removed: `Method` and
  `StatusCode`, the only types the SDK used from it, are vendored from
  http-types 2.12.0 (MIT OR Apache-2.0) into `sdk/core/src/http_compat`.
- `azure_identity`: the `client_certificate_credentials` example and its
  `azure_security_keyvault` dev-dependency are removed (keyvault is not embedded).
- `azure_svc_blobstorage`: the API versions other than `package-2021-12` are removed.

## Tests

```sh
cd third_party/azure-sdk-for-rust
cargo test -p azure_core -p azure_storage -p azure_storage_blobs
```

`libs/remote_storage/tests/test_real_azure.rs` exercises the SDK against Azurite
in CI, and against a real account when `AZURE_STORAGE_ACCOUNT_DEV` is configured.
