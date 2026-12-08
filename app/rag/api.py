from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from .engine import RagBusy


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=300)
    mode: Literal["vector", "bm25", "rrf", "hybrid"] = "hybrid"
    top_k: int = Field(default=5, ge=1, le=20, strict=True)


def install_routes(app, engine, storage):
    router = APIRouter(prefix="/api/rag", tags=["knowledge"])

    def require_course(course_id):
        if not storage.get_course(course_id):
            raise HTTPException(404, "课程不存在。")

    @router.get("/status")
    def status():
        return {
            "enabled": True, "storage": engine.repository.engine.dialect.name,
            "embedding": engine.config.embedding_model,
            "reranker": engine.config.reranker_model or "weighted-evidence-features-v1",
            "pipeline": ["LlamaIndex", "FAISS", "BM25", "RRF", "rerank"],
            "index_policy": "Build on first query; revalidate source revision on every query.",
        }

    @router.post("/courses/{course_id}/search")
    def search(course_id: str, body: SearchInput):
        require_course(course_id)
        try:
            return engine.search(course_id, body.question, body.mode, body.top_k)
        except RagBusy as error:
            raise HTTPException(429, str(error)) from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        except (OSError, RuntimeError, SQLAlchemyError):
            raise HTTPException(503, "向量模型或知识库暂不可用，请检查配置及服务日志。") from None

    @router.post("/courses/{course_id}/index")
    def index(course_id: str):
        require_course(course_id)
        try:
            state, coverage = engine.ensure_index(course_id, force=True)
            return {
                "revision": state["revision"], "chunks": len(state["sources"]),
                "embedding": state["embedding"], "coverage": coverage,
            }
        except RagBusy as error:
            raise HTTPException(429, str(error)) from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        except (OSError, RuntimeError, SQLAlchemyError):
            raise HTTPException(503, "建立索引失败，请检查向量模型及知识库连接。") from None

    @router.get("/courses/{course_id}/history")
    def history(course_id: str):
        require_course(course_id)
        try:
            return {"items": engine.repository.history(course_id)}
        except SQLAlchemyError:
            raise HTTPException(503, "检索记录暂不可用，请检查知识库连接。") from None

    app.include_router(router)
