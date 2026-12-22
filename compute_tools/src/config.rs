use anyhow::Result;
use std::fmt::Write as FmtWrite;
use std::fs::{File, OpenOptions};
use std::io;
use std::io::Write;
use std::io::prelude::*;
use std::path::Path;

use compute_api::responses::TlsConfig;
use compute_api::spec::{
    ComputeAudit, ComputeMode, ComputeSpec, DatabricksSettings, GenericOption,
};

use crate::compute::ComputeNodeParams;
use crate::pg_helpers::{
    DatabricksSettingsExt as _, GenericOptionExt, GenericOptionsSearch, PgOptionsSerialize,
    escape_conf_value,
};
use crate::tls::{self, SERVER_CRT, SERVER_KEY};

use postgres_versioninfo::PgMajorVersion;
use utils::shard::{ShardIndex, ShardNumber};

/// Check that `line` is inside a text file and put it there if it is not.
/// Create file if it doesn't exist.
pub fn line_in_file(path: &Path, line: &str) -> Result<bool> {
    let mut file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .append(false)
        .truncate(false)
        .open(path)?;
    let buf = io::BufReader::new(&file);
    let mut count: usize = 0;

    for l in buf.lines() {
        if l? == line {
            return Ok(false);
        }
        count = 1;
    }

    write!(file, "{}{}", "\n".repeat(count), line)?;
    Ok(true)
}

/// Storage settings that compute_ctl writes from the spec's dedicated fields.
/// Returns the names of the GUCs it wrote: the same names in
/// `cluster.settings` must not override them (see [`write_cluster_settings`]).
fn write_storage_settings<W: Write>(w: &mut W, spec: &ComputeSpec) -> Result<Vec<&'static str>> {
    let mut written = Vec::new();
    writeln!(w, "# Neon storage settings")?;
    writeln!(w)?;
    if let Some(conninfo) = &spec.pageserver_connection_info {
        // Stripe size GUC should be defined prior to connection string
        if let Some(stripe_size) = conninfo.stripe_size {
            writeln!(
                w,
                "# from compute spec's pageserver_connection_info.stripe_size field"
            )?;
            writeln!(w, "neon.stripe_size={stripe_size}")?;
            written.push("neon.stripe_size");
        }

        let mut libpq_urls: Option<Vec<String>> = Some(Vec::new());
        let num_shards = if conninfo.shard_count.0 == 0 {
            1 // unsharded, treat it as a single shard
        } else {
            conninfo.shard_count.0
        };

        for shard_number in 0..num_shards {
            let shard_index = ShardIndex {
                shard_number: ShardNumber(shard_number),
                shard_count: conninfo.shard_count,
            };
            let info = conninfo.shards.get(&shard_index).ok_or_else(|| {
                anyhow::anyhow!(
                    "shard {shard_index} missing from pageserver_connection_info shard map"
                )
            })?;

            let first_pageserver = info
                .pageservers
                .first()
                .expect("must have at least one pageserver");

            // Add the libpq URL to the array, or if the URL is missing, reset the array
            // forgetting any previous entries. All servers must have a libpq URL, or none
            // at all.
            if let Some(url) = &first_pageserver.libpq_url {
                if let Some(ref mut urls) = libpq_urls {
                    urls.push(url.clone());
                }
            } else {
                libpq_urls = None
            }
        }
        if let Some(libpq_urls) = libpq_urls {
            writeln!(
                w,
                "# derived from compute spec's pageserver_connection_info field"
            )?;
            writeln!(
                w,
                "neon.pageserver_connstring={}",
                escape_conf_value(&libpq_urls.join(","))
            )?;
            written.push("neon.pageserver_connstring");
        } else {
            writeln!(w, "# no neon.pageserver_connstring")?;
        }
    } else {
        // Stripe size GUC should be defined prior to connection string
        if let Some(stripe_size) = spec.shard_stripe_size {
            writeln!(w, "# from compute spec's shard_stripe_size field")?;
            writeln!(w, "neon.stripe_size={stripe_size}")?;
            written.push("neon.stripe_size");
        }
        if let Some(s) = &spec.pageserver_connstring {
            writeln!(w, "# from compute spec's pageserver_connstring field")?;
            writeln!(w, "neon.pageserver_connstring={}", escape_conf_value(s))?;
            written.push("neon.pageserver_connstring");
        }
    }

    if !spec.safekeeper_connstrings.is_empty() {
        let mut neon_safekeepers_value = String::new();
        tracing::info!(
            "safekeepers_connstrings is not zero, gen: {:?}",
            spec.safekeepers_generation
        );
        // If generation is given, prepend sk list with g#number:
        if let Some(generation) = spec.safekeepers_generation {
            write!(neon_safekeepers_value, "g#{generation}:")?;
        }
        neon_safekeepers_value.push_str(&spec.safekeeper_connstrings.join(","));
        writeln!(
            w,
            "neon.safekeepers={}",
            escape_conf_value(&neon_safekeepers_value)
        )?;
        written.push("neon.safekeepers");
    }
    if let Some(s) = &spec.tenant_id {
        writeln!(w, "neon.tenant_id={}", escape_conf_value(&s.to_string()))?;
        written.push("neon.tenant_id");
    }
    if let Some(s) = &spec.timeline_id {
        writeln!(w, "neon.timeline_id={}", escape_conf_value(&s.to_string()))?;
        written.push("neon.timeline_id");
    }

    Ok(written)
}

/// Append the spec's `cluster.settings`, without the storage GUCs that were
/// already written from the spec's dedicated fields.
///
/// postgresql.conf keeps the last value of a setting, so `neon.safekeepers`
/// without a generation in `cluster.settings` used to replace, silently, the
/// value with a generation written from `safekeeper_connstrings` and
/// `safekeepers_generation`. When the dedicated field is absent, the value
/// from `cluster.settings` is still used.
fn write_cluster_settings<W: Write>(
    w: &mut W,
    spec: &ComputeSpec,
    storage_gucs: &[&str],
) -> Result<()> {
    let Some(settings) = &spec.cluster.settings else {
        return Ok(());
    };
    let mut kept = Vec::with_capacity(settings.len());
    for setting in settings {
        if storage_gucs
            .iter()
            .any(|guc| guc.eq_ignore_ascii_case(&setting.name))
        {
            tracing::warn!(
                "ignoring {} from the spec's cluster.settings: it is set from the spec's dedicated field",
                setting.name
            );
        } else {
            kept.push(setting.clone());
        }
    }
    writeln!(w, "# Managed by compute_ctl: begin")?;
    write!(w, "{}", Some(kept).as_pg_settings())?;
    writeln!(w, "# Managed by compute_ctl: end")?;
    Ok(())
}

/// Create or completely rewrite configuration file specified by `path`
#[allow(clippy::too_many_arguments)]
pub fn write_postgres_conf(
    pgdata_path: &Path,
    params: &ComputeNodeParams,
    spec: &ComputeSpec,
    postgres_port: Option<u16>,
    extension_server_port: u16,
    tls_config: &Option<TlsConfig>,
    databricks_settings: Option<&DatabricksSettings>,
    lakebase_mode: bool,
) -> Result<()> {
    let path = pgdata_path.join("postgresql.conf");
    // File::create() destroys the file content if it exists.
    let mut file = File::create(path)?;

    // Write the postgresql.conf content from the spec file as is.
    if let Some(conf) = &spec.cluster.postgresql_conf {
        writeln!(file, "{conf}")?;
    }

    // Add options for connecting to storage
    let storage_gucs = write_storage_settings(&mut file, spec)?;

    if let Some(s) = &spec.project_id {
        writeln!(file, "neon.project_id={}", escape_conf_value(s))?;
    }
    if let Some(s) = &spec.branch_id {
        writeln!(file, "neon.branch_id={}", escape_conf_value(s))?;
    }
    if let Some(s) = &spec.endpoint_id {
        writeln!(file, "neon.endpoint_id={}", escape_conf_value(s))?;
    }

    // tls
    if let Some(tls_config) = tls_config {
        writeln!(file, "ssl = on")?;

        // postgres requires the keyfile to be in a secure file,
        // currently too complicated to ensure that at the VM level,
        // so we just copy them to another file instead. :shrug:
        tls::update_key_path_blocking(pgdata_path, tls_config);

        // these are the default, but good to be explicit.
        writeln!(file, "ssl_cert_file = '{SERVER_CRT}'")?;
        writeln!(file, "ssl_key_file = '{SERVER_KEY}'")?;
    }

    // Locales
    if cfg!(target_os = "macos") {
        writeln!(file, "lc_messages='C'")?;
        writeln!(file, "lc_monetary='C'")?;
        writeln!(file, "lc_time='C'")?;
        writeln!(file, "lc_numeric='C'")?;
    } else {
        writeln!(file, "lc_messages='C.UTF-8'")?;
        writeln!(file, "lc_monetary='C.UTF-8'")?;
        writeln!(file, "lc_time='C.UTF-8'")?;
        writeln!(file, "lc_numeric='C.UTF-8'")?;
    }

    writeln!(file, "neon.compute_mode={}", spec.mode.to_type_str())?;
    match spec.mode {
        ComputeMode::Primary => {}
        ComputeMode::Static(lsn) => {
            // hot_standby is 'on' by default, but let's be explicit
            writeln!(file, "hot_standby=on")?;
            writeln!(file, "recovery_target_lsn='{lsn}'")?;
        }
        ComputeMode::Replica => {
            // hot_standby is 'on' by default, but let's be explicit
            writeln!(file, "hot_standby=on")?;
        }
    }

    if cfg!(target_os = "linux") {
        // Check /proc/sys/vm/overcommit_memory -- if it equals 2 (i.e. linux memory overcommit is
        // disabled), then the control plane has enabled swap and we should set
        // dynamic_shared_memory_type = 'mmap'.
        //
        // This is (maybe?) temporary - for more, see https://github.com/neondatabase/cloud/issues/12047.
        let overcommit_memory_contents = std::fs::read_to_string("/proc/sys/vm/overcommit_memory")
            // ignore any errors - they may be expected to occur under certain situations (e.g. when
            // not running in Linux).
            .unwrap_or_else(|_| String::new());
        if overcommit_memory_contents.trim() == "2" {
            let opt = GenericOption {
                name: "dynamic_shared_memory_type".to_owned(),
                value: Some("mmap".to_owned()),
                vartype: "enum".to_owned(),
            };

            writeln!(file, "{}", opt.to_pg_setting())?;
        }
    }

    writeln!(
        file,
        "neon.privileged_role_name={}",
        escape_conf_value(params.privileged_role_name.as_str())
    )?;

    // Since v18, reads go through the AIO subsystem. The neon smgr completes
    // them synchronously in the backend anyway, and the read stream code only
    // issues prefetch requests (smgrprefetch()) with io_method=sync.
    let pg_version = params
        .pgversion
        .trim_start_matches('v')
        .parse::<PgMajorVersion>();
    if matches!(pg_version, Ok(v) if v >= PgMajorVersion::PG18) {
        writeln!(file, "io_method=sync")?;
    }

    // If there are any extra options in the 'settings' field, append those
    write_cluster_settings(&mut file, spec, &storage_gucs)?;

    // If base audit logging is enabled, configure it.
    // In this setup, the audit log will be written to the standard postgresql log.
    //
    // If compliance audit logging is enabled, configure pgaudit.
    //
    // Note, that this is called after the settings from spec are written.
    // This way we always override the settings from the spec
    // and don't allow the user or the control plane admin to change them.
    match spec.audit_log_level {
        ComputeAudit::Disabled => {}
        ComputeAudit::Log | ComputeAudit::Base => {
            writeln!(file, "# Managed by compute_ctl base audit settings: start")?;
            writeln!(file, "pgaudit.log='ddl,role'")?;
            // Disable logging of catalog queries to reduce the noise
            writeln!(file, "pgaudit.log_catalog=off")?;

            if let Some(libs) = spec.cluster.settings.find("shared_preload_libraries") {
                let mut extra_shared_preload_libraries = String::new();
                if !libs.contains("pgaudit") {
                    extra_shared_preload_libraries.push_str(",pgaudit");
                }
                writeln!(
                    file,
                    "shared_preload_libraries='{libs}{extra_shared_preload_libraries}'"
                )?;
            } else {
                // Typically, this should be unreacheable,
                // because we always set at least some shared_preload_libraries in the spec
                // but let's handle it explicitly anyway.
                writeln!(file, "shared_preload_libraries='neon,pgaudit'")?;
            }
            writeln!(file, "# Managed by compute_ctl base audit settings: end")?;
        }
        ComputeAudit::Hipaa | ComputeAudit::Extended | ComputeAudit::Full => {
            writeln!(
                file,
                "# Managed by compute_ctl compliance audit settings: begin"
            )?;
            // Enable logging of parameters.
            // This is very verbose and may contain sensitive data.
            if spec.audit_log_level == ComputeAudit::Full {
                writeln!(file, "pgaudit.log_parameter=on")?;
                writeln!(file, "pgaudit.log='all'")?;
            } else {
                writeln!(file, "pgaudit.log_parameter=off")?;
                writeln!(file, "pgaudit.log='all, -misc'")?;
            }
            // Disable logging of catalog queries
            // The catalog doesn't contain sensitive data, so we don't need to audit it.
            writeln!(file, "pgaudit.log_catalog=off")?;
            // Set log rotation to 5 minutes
            // TODO: tune this after performance testing
            writeln!(file, "pgaudit.log_rotation_age=5")?;

            // Enable audit logs for pg_session_jwt extension
            // TODO: Consider a good approach for shipping pg_session_jwt logs to the same sink as
            // pgAudit - additional context in https://github.com/neondatabase/cloud/issues/28863
            //
            // writeln!(file, "pg_session_jwt.audit_log=on")?;

            // Add audit shared_preload_libraries, if they are not present.
            //
            // The caller who sets the flag is responsible for ensuring that the necessary
            // shared_preload_libraries are present in the compute image,
            // otherwise the compute start will fail.
            if let Some(libs) = spec.cluster.settings.find("shared_preload_libraries") {
                let mut extra_shared_preload_libraries = String::new();
                if !libs.contains("pgaudit") {
                    extra_shared_preload_libraries.push_str(",pgaudit");
                }
                if !libs.contains("pgauditlogtofile") {
                    extra_shared_preload_libraries.push_str(",pgauditlogtofile");
                }
                writeln!(
                    file,
                    "shared_preload_libraries='{libs}{extra_shared_preload_libraries}'"
                )?;
            } else {
                // Typically, this should be unreacheable,
                // because we always set at least some shared_preload_libraries in the spec
                // but let's handle it explicitly anyway.
                writeln!(
                    file,
                    "shared_preload_libraries='neon,pgaudit,pgauditlogtofile'"
                )?;
            }
            writeln!(
                file,
                "# Managed by compute_ctl compliance audit settings: end"
            )?;
        }
    }

    writeln!(file, "neon.extension_server_port={extension_server_port}")?;

    if spec.drop_subscriptions_before_start {
        writeln!(file, "neon.disable_logical_replication_subscribers=true")?;
    } else {
        // be explicit about the default value
        writeln!(file, "neon.disable_logical_replication_subscribers=false")?;
    }

    // We need Postgres to send logs to rsyslog so that we can forward them
    // further to customers' log aggregation systems.
    if spec.logs_export_host.is_some() {
        writeln!(file, "log_destination='stderr,syslog'")?;
    }

    if lakebase_mode {
        // Explicitly set the port based on the connstr, overriding any previous port setting.
        // Note: It is important that we don't specify a different port again after this.
        let port = postgres_port.expect("port must be present in connstr");
        writeln!(file, "port = {port}")?;

        // This is databricks specific settings.
        // This should be at the end of the file but before `compute_ctl_temp_override.conf` below
        // so that it can override any settings above.
        // `compute_ctl_temp_override.conf` is intended to override any settings above during specific operations.
        // To prevent potential breakage in the future, we keep it above `compute_ctl_temp_override.conf`.
        writeln!(file, "# Databricks settings start")?;
        if let Some(settings) = databricks_settings {
            writeln!(file, "{}", settings.as_pg_settings())?;
        }
        writeln!(file, "# Databricks settings end")?;
    }

    // This is essential to keep this line at the end of the file,
    // because it is intended to override any settings above.
    writeln!(file, "include_if_exists = 'compute_ctl_temp_override.conf'")?;

    Ok(())
}

pub fn with_compute_ctl_tmp_override<F>(pgdata_path: &Path, options: &str, exec: F) -> Result<()>
where
    F: FnOnce() -> Result<()>,
{
    let path = pgdata_path.join("compute_ctl_temp_override.conf");
    let mut file = File::create(path)?;
    write!(file, "{options}")?;

    let res = exec();

    file.set_len(0)?;

    res
}

#[cfg(test)]
mod tests {
    use std::str::FromStr;

    use utils::id::{TenantId, TimelineId};
    use utils::shard::ShardStripeSize;

    use super::*;

    /// An old-style spec: the storage settings are only in `cluster.settings`.
    fn spec_with_settings_only() -> ComputeSpec {
        let file = File::open("tests/cluster_spec.json").unwrap();
        serde_json::from_reader(file).unwrap()
    }

    fn storage_and_cluster_settings(spec: &ComputeSpec) -> String {
        let mut conf = Vec::new();
        let storage_gucs = write_storage_settings(&mut conf, spec).unwrap();
        write_cluster_settings(&mut conf, spec, &storage_gucs).unwrap();
        String::from_utf8(conf).unwrap()
    }

    /// The value Postgres uses: the last assignment in the file, unquoted.
    fn effective(conf: &str, name: &str) -> Option<String> {
        conf.lines()
            .filter_map(|line| line.split_once('='))
            .filter(|(guc, _)| guc.trim().eq_ignore_ascii_case(name))
            .map(|(_, value)| value.trim().trim_matches('\'').to_string())
            .next_back()
    }

    #[test]
    fn dedicated_fields_override_cluster_settings() {
        let mut spec = spec_with_settings_only();
        let tenant_id = TenantId::from_str("11111111111111111111111111111111").unwrap();
        let timeline_id = TimelineId::from_str("22222222222222222222222222222222").unwrap();
        spec.safekeeper_connstrings = vec!["sk1:5454".to_string(), "sk2:5454".to_string()];
        spec.safekeepers_generation = Some(7);
        spec.pageserver_connstring = Some("postgresql://ps1:6400".to_string());
        spec.shard_stripe_size = Some(ShardStripeSize(2048));
        spec.tenant_id = Some(tenant_id);
        spec.timeline_id = Some(timeline_id);
        // The same GUC in another case is ignored too.
        spec.cluster.settings.as_mut().unwrap().push(GenericOption {
            name: "NEON.STRIPE_SIZE".to_string(),
            value: Some("1".to_string()),
            vartype: "integer".to_string(),
        });

        let conf = storage_and_cluster_settings(&spec);

        assert_eq!(
            effective(&conf, "neon.safekeepers").as_deref(),
            Some("g#7:sk1:5454,sk2:5454"),
            "{conf}"
        );
        assert_eq!(
            effective(&conf, "neon.pageserver_connstring").as_deref(),
            Some("postgresql://ps1:6400")
        );
        assert_eq!(
            effective(&conf, "neon.stripe_size").as_deref(),
            Some("2048")
        );
        assert_eq!(
            effective(&conf, "neon.tenant_id"),
            Some(tenant_id.to_string())
        );
        assert_eq!(
            effective(&conf, "neon.timeline_id"),
            Some(timeline_id.to_string())
        );
        // The other settings are kept.
        assert_eq!(effective(&conf, "wal_level").as_deref(), Some("logical"));
        assert_eq!(
            effective(&conf, "synchronous_standby_names").as_deref(),
            Some("walproposer")
        );
    }

    #[test]
    fn cluster_settings_used_without_dedicated_fields() {
        let spec = spec_with_settings_only();
        assert!(spec.safekeeper_connstrings.is_empty());
        assert!(spec.tenant_id.is_none() && spec.pageserver_connstring.is_none());

        let conf = storage_and_cluster_settings(&spec);

        assert_eq!(
            effective(&conf, "neon.safekeepers").as_deref(),
            Some("127.0.0.1:6502,127.0.0.1:6503,127.0.0.1:6501,127.0.0.1:6502")
        );
        assert_eq!(
            effective(&conf, "neon.tenant_id").as_deref(),
            Some("b0554b632bd4d547a63b86c3630317e8")
        );
        assert_eq!(
            effective(&conf, "neon.timeline_id").as_deref(),
            Some("2414a61ffc94e428f14b5758fe308e13")
        );
        assert_eq!(
            effective(&conf, "neon.pageserver_connstring").as_deref(),
            Some("host=127.0.0.1 port=6400")
        );
    }
}
