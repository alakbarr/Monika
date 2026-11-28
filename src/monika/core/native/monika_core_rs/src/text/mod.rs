//! Text processing kernels (HTML stripping, Jaccard similarity).

pub mod html_strip;
pub mod jaccard;

pub use html_strip::*;
pub use jaccard::*;
