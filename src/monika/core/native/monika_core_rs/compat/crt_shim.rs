#![no_std]
#![allow(non_snake_case, non_upper_case_globals)]

use core::arch::{asm, global_asm};

extern "system" {
    fn ExitProcess(exit_code: u32) -> !;
}

#[cfg(exe_entry)]
extern "C" {
    fn main(argc: i32, argv: *const *const u8) -> i32;
}

#[no_mangle]
pub static _fltused: i32 = 0;

#[no_mangle]
pub static mut _tls_index: u32 = 0;

#[link_section = ".tls"]
#[used]
static mut _tls_start_marker: u32 = 0;

#[link_section = ".tls$ZZZ"]
#[used]
static mut _tls_end_marker: u32 = 0;

#[link_section = ".CRT$XLA"]
#[used]
static __xl_a: usize = 0;

#[link_section = ".CRT$XLZ"]
#[used]
static __xl_z: usize = 0;

#[repr(C)]
pub struct ImageTlsDirectory64 {
    start_address_of_raw_data: *const u32,
    end_address_of_raw_data: *const u32,
    address_of_index: *mut u32,
    address_of_callbacks: *const usize,
    size_of_zero_fill: u32,
    characteristics: u32,
}

unsafe impl Sync for ImageTlsDirectory64 {}

#[link_section = ".rdata$T"]
#[no_mangle]
#[used]
pub static _tls_used: ImageTlsDirectory64 = ImageTlsDirectory64 {
    start_address_of_raw_data: core::ptr::addr_of!(_tls_start_marker),
    end_address_of_raw_data: core::ptr::addr_of!(_tls_end_marker),
    address_of_index: core::ptr::addr_of_mut!(_tls_index),
    address_of_callbacks: core::ptr::addr_of!(__xl_a).wrapping_add(1),
    size_of_zero_fill: 0,
    characteristics: 0,
};

#[export_name = "??_7type_info@@6B@"]
pub static TYPE_INFO_VFTABLE: [usize; 2] = [0; 2];

#[no_mangle]
pub extern "system" fn _DllMainCRTStartup(_hinst: usize, _reason: u32, _reserved: usize) -> i32 {
    1
}

#[cfg(exe_entry)]
static EXE_NAME: &[u8] = b"monika_core_rs_test.exe\0";

#[cfg(exe_entry)]
#[no_mangle]
pub extern "C" fn mainCRTStartup() -> ! {
    let argv: [*const u8; 2] = [EXE_NAME.as_ptr(), core::ptr::null()];
    unsafe {
        let code = main(1, argv.as_ptr());
        ExitProcess(code as u32);
    }
}

#[no_mangle]
pub extern "C" fn __CxxFrameHandler3(
    _p_except: *mut u8,
    _rn: usize,
    _p_context: *mut u8,
    _p_dcontext: *mut u8,
) -> i32 {
    1
}

#[no_mangle]
pub extern "C" fn _CxxThrowException(_p_exception: *const u8, _p_throw_info: *const u8) -> ! {
    unsafe { ExitProcess(101) }
}

#[no_mangle]
pub unsafe extern "C" fn memcpy(dst: *mut u8, src: *const u8, n: usize) -> *mut u8 {
    if n > 0 {
        asm!(
            "rep movsb",
            inout("rdi") dst => _,
            inout("rsi") src => _,
            inout("rcx") n => _,
            options(nostack, preserves_flags),
        );
    }
    dst
}

#[no_mangle]
pub unsafe extern "C" fn memmove(dst: *mut u8, src: *const u8, n: usize) -> *mut u8 {
    if n == 0 || dst as usize == src as usize {
        return dst;
    }
    if (dst as usize) < (src as usize) {
        asm!(
            "rep movsb",
            inout("rdi") dst => _,
            inout("rsi") src => _,
            inout("rcx") n => _,
            options(nostack, preserves_flags),
        );
    } else {
        let d = dst.add(n - 1);
        let s = src.add(n - 1);
        // NOTE: Do NOT pass preserves_flags because std/cld modify DF.
        asm!(
            "std",
            "rep movsb",
            "cld",
            inout("rdi") d => _,
            inout("rsi") s => _,
            inout("rcx") n => _,
            options(nostack),
        );
    }
    dst
}

#[no_mangle]
pub unsafe extern "C" fn memset(dst: *mut u8, c: i32, n: usize) -> *mut u8 {
    if n > 0 {
        let byte = c as u8;
        asm!(
            "rep stosb",
            inout("rdi") dst => _,
            inout("rcx") n => _,
            in("al") byte,
            options(nostack, preserves_flags),
        );
    }
    dst
}

#[no_mangle]
pub unsafe extern "C" fn memcmp(a: *const u8, b: *const u8, n: usize) -> i32 {
    let mut i = 0usize;
    while i + 8 <= n {
        let wa = core::ptr::read_unaligned(a.add(i) as *const u64);
        let wb = core::ptr::read_unaligned(b.add(i) as *const u64);
        if wa != wb {
            break;
        }
        i += 8;
    }
    while i < n {
        let av = *a.add(i);
        let bv = *b.add(i);
        if av != bv {
            return (av as i32) - (bv as i32);
        }
        i += 1;
    }
    0
}

#[cfg(target_arch = "x86_64")]
global_asm!(
    ".global __chkstk",
    "__chkstk:",
    "sub rsp, 0x10",
    "mov [rsp], r10",
    "mov [rsp + 8], r11",
    "xor r11, r11",
    "lea r10, [rsp + 0x18]",
    "sub r10, rax",
    "cmovb r10, r11",
    "mov r11, gs:[0x10]",
    "cmp r10, r11",
    "jae 2f",
    "and r10, -0x1000",
    "1:",
    "lea r11, [r11 - 0x1000]",
    "test byte ptr [r11], 0",
    "cmp r10, r11",
    "jne 1b",
    "2:",
    "mov r10, [rsp]",
    "mov r11, [rsp + 8]",
    "add rsp, 0x10",
    "ret",
);
