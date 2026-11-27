use std::env;

fn main() {
    println!("cargo::rustc-check-cfg=cfg(monika_crt_shim)");
    println!("cargo::rerun-if-env-changed=LIB");

    let is_windows_msvc = env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows")
        && env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc");
    if !is_windows_msvc {
        return;
    }

    let has_msvc_lib = env::var_os("LIB").is_some_and(|lib_var| {
        env::split_paths(&lib_var).any(|dir| dir.join("msvcrt.lib").is_file())
    });
    if !has_msvc_lib {
        // MSVC-less hosts link against compat/crt_shim.rs where _CxxThrowException aborts (ExitProcess(101)).
        println!("cargo::rustc-cfg=monika_crt_shim");
    }
}
