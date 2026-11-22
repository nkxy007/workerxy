import logging
from langchain.chat_models import init_chat_model
from langchain_core.language_models.chat_models import BaseChatModel

logger = logging.getLogger(__name__)

class LLMFactory:
    """
    Factory class to dynamically load LLM providers based on model name prefixes.
    """

    @staticmethod
    def _determine_provider(model_name: str) -> str:
        """
        Determine the provider based on the model name prefix.
        """
        model_name_lower = model_name.lower()
        if "__" in model_name_lower:
            prefix = model_name_lower.split("__")[0]
            prefix_map = {
                "openai": "openai",
                "anthropic": "anthropic",
                "google": "google_genai",
                "google_genai": "google_genai",
                "gemini": "google_genai",
                "deepseek": "deepseek",
                "xai": "xai",
                "groq": "groq",
                "airgap": "airgap",
                "ollama": "ollama",
                "proxied": "llm_proxy",
                "cerebras": "cerebras",
            }
            if prefix in prefix_map:
                return prefix_map[prefix]

        if model_name_lower.startswith("gpt"):
            return "openai"
        elif model_name_lower.startswith("claude"):
            return "anthropic"
        elif model_name_lower.startswith(("gemini", "google", "models/")):
            return "google_genai"
        elif model_name_lower.startswith(("grok", "xai")):
            return "xai"
        elif model_name_lower.startswith("openai/gpt-oss-120b"):
            return "groq"
        elif model_name_lower.startswith("deepseek"):
            return "deepseek"
        elif model_name_lower.startswith("airgap"):
            return "airgap"
        elif model_name_lower.startswith("ollama"):
            return "ollama"
        elif model_name_lower.startswith("proxied-"):
            return "llm_proxy"
        elif model_name_lower.startswith(("cerebras_", "cerebras-", "cerebras")):
            return "cerebras"
        # Default to openai for unrecognized prefixes
        return "openai"

    @classmethod
    def get_llm(cls, model_name: str, **kwargs) -> BaseChatModel:
        import os
        if os.getenv("WORKERXY_DEFER_MODEL_CLIENTS", "false").lower() == "true":
            from utils.lazy_model import DeferredChatModel
            return DeferredChatModel(model_name, lambda: cls._create_llm(model_name, **kwargs))
        return cls._create_llm(model_name, **kwargs)

    @classmethod
    def _create_llm(cls, model_name: str, **kwargs) -> BaseChatModel:
        """
        Initialize and return a chat model.

        Args:
            model_name: The name of the model (e.g., 'gpt-4o', 'claude-3-5-sonnet').
            **kwargs: Additional configuration parameters.
        """
        # 1. Parse named model aliases or hyphenated effort suffixes
        named_alias_map = {
            # OpenAI Sol
            "gpt-5.6-sol-medium": ("gpt-5.6-sol", "medium"),
            "gpt-5.6-sol-high": ("gpt-5.6-sol", "high"),
            "gpt-5.6-sol-xhigh": ("gpt-5.6-sol", "high"),
            "gpt-5.6-sol-max": ("gpt-5.6-sol", "high"),
            # OpenAI Terra
            "gpt-5.6-terra-low": ("gpt-5.6-terra", "low"),
            "gpt-5.6-terra-medium": ("gpt-5.6-terra", "medium"),
            "gpt-5.6-terra-high": ("gpt-5.6-terra", "high"),
            "gpt-5.6-terra-xhigh": ("gpt-5.6-terra", "high"),
            # OpenAI Luna
            "gpt-5.6-luna-low": ("gpt-5.6-luna", "low"),
            "gpt-5.6-luna-medium": ("gpt-5.6-luna", "medium"),
            "gpt-5.6-luna-high": ("gpt-5.6-luna", "high"),
            "gpt-5.6-luna-xhigh": ("gpt-5.6-luna", "high"),
            # OpenAI GPT-5.1
            "gpt-5.1-medium": ("gpt-5.1", "medium"),
            "gpt-5.1-high": ("gpt-5.1", "high"),
            "gpt-5.5-medium": ("gpt-5.5", "medium"),
            "gpt-5.5-pro-medium": ("gpt-5.5-pro", "medium"),
            # Claude Fable / Opus / Sonnet
            "claude-5-fable-medium": ("claude-fable-5", "medium"),
            "claude-5-fable-high": ("claude-fable-5", "high"),
            "claude-4.8-opus-medium": ("claude-opus-4.8", "medium"),
            "claude-4.8-opus-high": ("claude-opus-4.8", "high"),
            "claude-4.8-sonnet-medium": ("claude-sonnet-4.8", "medium"),
            "claude-4.8-sonnet-high": ("claude-sonnet-4.8", "high"),
            "claude-4.5-sonnet": ("claude-sonnet-4-5-20250929", None),
            # xAI Grok
            "grok-4.5-low": ("grok-4.5", "low"),
            "grok-4.5-medium": ("grok-4.5", "medium"),
            "grok-4.5-high": ("grok-4.5", "high"),
            # Google Gemini
            "gemini-3.5-flash-medium": ("gemini-3.5-flash", "medium"),
            "gemini-3.5-flash-lite-medium": ("gemini-3.5-flash-lite", "medium"),
            "gemini-3.1-flash-lite": ("gemini-3.1-flash-lite-preview", None),
            "gemini-3.1-pro": ("gemini-3.1-pro-preview", None),
            "gemini-3-flash": ("gemini-3-flash-preview", None),
            "gemini-3-pro": ("gemini-3-pro", None),
            "gemini_3_1_flash_lite_model": ("gemini-3.1-flash-lite-preview", None),
            "gemini_3_1_pro_model": ("gemini-3.1-pro-preview", None),
            "gemini_3_5_flash_medium_model": ("gemini-3.5-flash", "medium"),
            "googla_light_model": ("gemini-3-flash-preview", None),
            "googla_heavy_model": ("gemini-3-pro", None),
        }

        extracted_effort = None
        if model_name in named_alias_map:
            model_name, extracted_effort = named_alias_map[model_name]
        elif "__" in model_name:
            # 2. Handle double-underscore dynamic format: provider__model[__effort]
            parts = model_name.split("__")
            model_name = parts[1].strip()
            if len(parts) > 2 and parts[2].strip():
                extracted_effort = parts[2].strip()

        # 3. Check kwargs for reasoning effort or reasoning dict
        if not extracted_effort:
            if "reasoning_effort" in kwargs and kwargs["reasoning_effort"] is not None:
                extracted_effort = kwargs.pop("reasoning_effort")
            elif "reasoning" in kwargs and isinstance(kwargs["reasoning"], dict):
                extracted_effort = kwargs["reasoning"].get("effort")
            elif "thinking_level" in kwargs and kwargs["thinking_level"] is not None:
                extracted_effort = kwargs.pop("thinking_level")
            elif "effort" in kwargs and kwargs["effort"] is not None:
                extracted_effort = kwargs.pop("effort")

        # Always clean up raw reasoning kwargs so duplicate/invalid parameters are not passed to providers
        kwargs.pop("reasoning", None)
        kwargs.pop("reasoning_effort", None)
        kwargs.pop("thinking_level", None)
        kwargs.pop("thinking_budget", None)
        kwargs.pop("effort", None)

        provider = cls._determine_provider(model_name)

        # Provider-specific parameter adaptation for reasoning effort / thinking
        if provider == "google_genai":
            kwargs.pop("use_responses_api", None)
            if extracted_effort:
                effort_str = str(extracted_effort).strip().lower()
                if effort_str in ("minimal", "low", "medium", "high"):
                    kwargs["thinking_level"] = effort_str
                elif effort_str.isdigit() or effort_str == "-1":
                    kwargs["thinking_budget"] = int(effort_str)
                else:
                    kwargs["thinking_level"] = effort_str
        elif provider == "anthropic":
            kwargs.pop("use_responses_api", None)
            if extracted_effort:
                effort_str = str(extracted_effort).strip().lower()
                if effort_str in ("low", "medium", "high"):
                    kwargs["effort"] = effort_str
                else:
                    kwargs["effort"] = effort_str
        elif provider in ("openai", "xai", "deepseek", "cerebras", "groq"):
            if provider != "openai":
                kwargs.pop("use_responses_api", None)
            if extracted_effort:
                kwargs["reasoning_effort"] = str(extracted_effort).strip().lower()
        else:
            kwargs.pop("use_responses_api", None)

        from utils.credentials_helper import get_credential
        from pydantic import SecretStr
        import os

        if provider == "openai":
            api_key = kwargs.get("api_key") or kwargs.get("openai_api_key") or get_credential("OPENAI_API_KEY") or get_credential("OPENAI_KEY") or "no-api-key-provided"
            api_key_str = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
            kwargs["api_key"] = api_key_str
            kwargs["openai_api_key"] = api_key_str
            os.environ["OPENAI_API_KEY"] = api_key_str
        elif provider == "deepseek":
            api_key = kwargs.get("api_key") or get_credential("DEEPSEEK_API_KEY") or get_credential("DEEPSEEK_KEY") or "no-api-key-provided"
            api_key_str = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
            kwargs["api_key"] = api_key_str
            os.environ["DEEPSEEK_API_KEY"] = api_key_str
        elif provider == "anthropic":
            api_key = kwargs.get("api_key") or get_credential("ANTHROPIC_API_KEY") or get_credential("ANTHROPIC_KEY") or "no-api-key-provided"
            api_key_str = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
            kwargs["api_key"] = api_key_str
            os.environ["ANTHROPIC_API_KEY"] = api_key_str
        elif provider == "google_genai":
            api_key = kwargs.get("api_key") or get_credential("GOOGLE_API_KEY") or get_credential("GEMINI_KEY") or "no-api-key-provided"
            api_key_str = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
            kwargs["api_key"] = api_key_str
            os.environ["GOOGLE_API_KEY"] = api_key_str
            os.environ["GEMINI_KEY"] = api_key_str

        logger.info(f"Initializing LLM: model={model_name}, provider={provider}")

        if provider == "airgap":
            from langchain_openai import ChatOpenAI
            import httpx
            from utils.credentials_helper import get_credential
            
            api_base = kwargs.pop("base_url", None) or get_credential("LLM_GATEWAY_URL")
            http_client = httpx.Client(verify=False)
            http_a_client = httpx.AsyncClient(verify=False)
            
            return ChatOpenAI(
                model=model_name,
                http_client=http_client,
                http_async_client=http_a_client,
                base_url=api_base,
                **kwargs
            )
            
        elif provider == "ollama":
            from langchain_community.chat_models import ChatOllama
            
            # Extract the raw model tag, e.g. 'ollama-gemma4:31b' -> 'gemma4:31b'
            extracted_model = model_name.split("ollama-", 1)[-1] if "ollama-" in model_name else model_name
            api_base = kwargs.pop("base_url", None) or "http://localhost:11434"
            
            return ChatOllama(
                model=extracted_model,
                base_url=api_base,
                **kwargs
            )

        elif provider == "llm_proxy":
            from langchain_openai import ChatOpenAI
            import httpx
            from utils.credentials_helper import get_credential

            proxy_api_key  = kwargs.pop("api_key", None) or get_credential("LLM_PROXY_API_KEY")
            proxy_base_url = kwargs.pop("base_url", None) or get_credential("LLM_PROXY_BASE_URL")
            
            ssl_verify = kwargs.pop("ssl_verify", None)
            if ssl_verify is None:
                env_val = get_credential("LLM_PROXY_VERIFY_SSL") or "true"
                ssl_verify = env_val.strip().lower() not in ("false", "0", "no")

            if not proxy_base_url:
                raise ValueError(
                    "LLM proxy base URL is required. Set LLM_PROXY_BASE_URL env var "
                    "or pass --llm-proxy-base-url from CLI / the UI field."
                )

            # Strip "proxied-" prefix to get clean downstream model name
            downstream_model = model_name[len("proxied-"):] if model_name.startswith("proxied-") else model_name

            return ChatOpenAI(
                model=downstream_model,
                api_key=proxy_api_key,
                base_url=proxy_base_url,
                http_client=httpx.Client(verify=ssl_verify),
                http_async_client=httpx.AsyncClient(verify=ssl_verify),
                **kwargs
            )

        elif provider == "deepseek":
            from langchain_deepseek import ChatDeepSeek
            return ChatDeepSeek(
                model=model_name,
                **kwargs
            )
            
        elif provider == "cerebras":
            from langchain_cerebras import ChatCerebras
            from utils.credentials_helper import get_credential
            # Strip "cerebras_" prefix → the actual API model name
            actual_model = model_name[len("cerebras_"):] if model_name.startswith("cerebras_") else model_name
            api_key = kwargs.pop("api_key", None) or get_credential("CEREBRAS_API_KEY")
            return ChatCerebras(
                model=actual_model,
                api_key=api_key,
                **kwargs
            )
        
        return init_chat_model(
            model=model_name,
            model_provider=provider,
            **kwargs
        )
    @classmethod
    def get_embeddings(cls, model_name: str = "text-embedding-3-small", **kwargs):
        """
        Initialize and return an embeddings model.
        """
        provider = cls._determine_provider(model_name)
        
        from utils.credentials_helper import get_credential
        from pydantic import SecretStr
        import os

        if provider == "openai":
            from langchain_openai import OpenAIEmbeddings
            api_key = kwargs.get("api_key") or kwargs.get("openai_api_key") or get_credential("OPENAI_API_KEY") or get_credential("OPENAI_KEY") or "no-api-key-provided"
            api_key_str = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
            kwargs["api_key"] = api_key_str
            os.environ["OPENAI_API_KEY"] = api_key_str
            logger.info(f"Initializing OpenAIEmbeddings: model={model_name}")
            return OpenAIEmbeddings(model=model_name, **kwargs)
        elif provider == "google_genai":
            from langchain_google_genai import GoogleGenerativeAIEmbeddings
            api_key = kwargs.get("api_key") or get_credential("GOOGLE_API_KEY") or get_credential("GEMINI_KEY") or "no-api-key-provided"
            api_key_str = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
            kwargs["google_api_key"] = api_key_str
            os.environ["GOOGLE_API_KEY"] = api_key_str
            os.environ["GEMINI_KEY"] = api_key_str
            logger.info(f"Initializing GoogleGenerativeAIEmbeddings: model={model_name}")
            return GoogleGenerativeAIEmbeddings(model=model_name, **kwargs)
        elif provider == "llm_proxy":
            from langchain_openai import OpenAIEmbeddings
            import httpx

            proxy_api_key  = kwargs.pop("api_key", None) or get_credential("LLM_PROXY_API_KEY")
            proxy_base_url = kwargs.pop("base_url", None) or get_credential("LLM_PROXY_BASE_URL")
            
            ssl_verify = kwargs.pop("ssl_verify", None)
            if ssl_verify is None:
                env_val = get_credential("LLM_PROXY_VERIFY_SSL") or "true"
                ssl_verify = env_val.strip().lower() not in ("false", "0", "no")

            if not proxy_base_url:
                raise ValueError(
                    "LLM proxy base URL is required. Set LLM_PROXY_BASE_URL env var "
                    "or pass --llm-proxy-base-url from CLI / the UI field."
                )

            # Strip "proxied-" prefix to get clean downstream model name
            downstream_model = model_name[len("proxied-"):] if model_name.startswith("proxied-") else model_name

            logger.info(f"Initializing proxied OpenAIEmbeddings: model={downstream_model}")
            return OpenAIEmbeddings(
                model=downstream_model,
                api_key=proxy_api_key,
                base_url=proxy_base_url,
                http_client=httpx.Client(verify=ssl_verify),
                http_async_client=httpx.AsyncClient(verify=ssl_verify),
                **kwargs
            )
        
        # Default fallback
        from langchain_openai import OpenAIEmbeddings
        api_key = kwargs.get("api_key") or kwargs.get("openai_api_key") or get_credential("OPENAI_API_KEY") or get_credential("OPENAI_KEY") or "no-api-key-provided"
        api_key_str = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
        kwargs["api_key"] = api_key_str
        os.environ["OPENAI_API_KEY"] = api_key_str
        logger.warning(f"Unsupported embeddings provider for {model_name}, falling back to OpenAI.")
        return OpenAIEmbeddings(model="text-embedding-3-small", **kwargs)
