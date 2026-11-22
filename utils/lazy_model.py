"""Opt-in deferred model clients for non-interactive container startup."""
from threading import RLock
from typing import Any,Callable
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import PrivateAttr


class DeferredChatModel(BaseChatModel):
    model_name:str
    _factory:Callable=PrivateAttr()
    _resolved:Any=PrivateAttr(default=None)
    _lock:Any=PrivateAttr(default_factory=RLock)

    def __init__(self,model_name,factory):
        super().__init__(model_name=model_name)
        self._factory=factory

    @property
    def _llm_type(self):return 'deferred-workerxy'

    def resolve(self):
        with self._lock:
            if self._resolved is None:self._resolved=self._factory()
            return self._resolved

    def _generate(self,messages,stop=None,run_manager=None,**kwargs):
        return self.resolve()._generate(messages,stop=stop,run_manager=run_manager,**kwargs)

    async def _agenerate(self,messages,stop=None,run_manager=None,**kwargs):
        return await self.resolve()._agenerate(messages,stop=stop,run_manager=run_manager,**kwargs)

    def invoke(self,*args,**kwargs):return self.resolve().invoke(*args,**kwargs)
    async def ainvoke(self,*args,**kwargs):return await self.resolve().ainvoke(*args,**kwargs)
    def stream(self,*args,**kwargs):yield from self.resolve().stream(*args,**kwargs)
    async def astream(self,*args,**kwargs):
        async for chunk in self.resolve().astream(*args,**kwargs):yield chunk
    def bind_tools(self,*args,**kwargs):return self.resolve().bind_tools(*args,**kwargs)
    def with_structured_output(self,*args,**kwargs):return self.resolve().with_structured_output(*args,**kwargs)
    def get_num_tokens(self,*args,**kwargs):return self.resolve().get_num_tokens(*args,**kwargs)
    def get_num_tokens_from_messages(self,*args,**kwargs):return self.resolve().get_num_tokens_from_messages(*args,**kwargs)

    def __getattr__(self,name):
        try:return super().__getattr__(name)
        except AttributeError:
            if name.startswith('_'):raise
            return getattr(self.resolve(),name)
