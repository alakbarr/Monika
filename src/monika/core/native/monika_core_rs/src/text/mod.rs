//! Text processing kernels (HTML stripping, Jaccard similarity).

pub mod doc_score;
pub mod dedup;
pub mod html_strip;
pub mod jaccard;
pub mod news_verify;
pub mod telegram_html;

pub use dedup::*;
pub use doc_score::*;
pub use html_strip::*;
pub use jaccard::*;
pub use news_verify::*;
pub use telegram_html::*;
