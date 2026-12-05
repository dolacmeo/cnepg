//! 错误模型：RFC 9457 problem+json。
use axum::{
    extract::OriginalUri,
    http::{header, StatusCode},
    response::{IntoResponse, Response},
    Json,
};

use crate::api::dto::Problem;

/// 接口错误：映射为 problem+json。
#[derive(Debug, thiserror::Error)]
pub enum ApiError {
    /// 400：参数不合法。
    #[error("{0}")]
    BadRequest(String),
    /// 404：资源不存在。
    #[error("{0}")]
    NotFound(String),
    /// 500：内部错误（细节只写日志）。
    #[error("internal error: {0}")]
    Internal(#[from] anyhow::Error),
}

impl ApiError {
    fn parts(&self) -> (StatusCode, &'static str, Option<String>) {
        match self {
            ApiError::BadRequest(d) => (StatusCode::BAD_REQUEST, "Bad Request", Some(d.clone())),
            ApiError::NotFound(d) => (StatusCode::NOT_FOUND, "Not Found", Some(d.clone())),
            ApiError::Internal(e) => {
                tracing::error!(error = format!("{e:#}"), "request failed");
                (StatusCode::INTERNAL_SERVER_ERROR, "Internal Server Error", Some("internal error".into()))
            }
        }
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        let (status, title, detail) = self.parts();
        problem_response(status, title, detail, None)
    }
}

/// 构造 problem+json 响应。
pub fn problem_response(status: StatusCode, title: &str, detail: Option<String>, instance: Option<String>) -> Response {
    let problem = Problem {
        problem_type: format!("https://cnepg.dev/problems/{}", title.to_lowercase().replace(' ', "-")),
        title: title.to_string(),
        status: status.as_u16(),
        detail,
        instance,
    };
    (status, [(header::CONTENT_TYPE, "application/problem+json")], Json(problem)).into_response()
}

/// 未匹配路由（404）。
pub async fn not_found(OriginalUri(uri): OriginalUri) -> Response {
    problem_response(StatusCode::NOT_FOUND, "Not Found", Some(format!("no route for {}", uri.path())), Some(uri.path().to_string()))
}

/// 路由存在但方法不允许（405）。
pub async fn method_not_allowed(OriginalUri(uri): OriginalUri) -> Response {
    problem_response(
        StatusCode::METHOD_NOT_ALLOWED,
        "Method Not Allowed",
        Some(format!("method not allowed on {}", uri.path())),
        Some(uri.path().to_string()),
    )
}
