from openai import OpenAI
import os
import base64
from typing import ByteString, Optional
from anthropic import Anthropic
import requests
import json
import logging

logger = logging.getLogger(__name__)

def get_models_config():
    import os
    home_config = os.path.expanduser("~/.net-deepagent/models.json")
    if os.path.exists(home_config):
        try:
            with open(home_config, "r") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error reading {home_config}: {e}")
            
    project_config = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "models.json")
    if os.path.exists(project_config):
        try:
            with open(project_config, "r") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error reading {project_config}: {e}")
            
    return {}

class AIHelper:
    def __init__(self, key: Optional[str] = None, model: Optional[str] = None, intelligence=False) -> None:
        from utils.credentials_helper import get_credential
        from utils.model_registry import ModelRegistry, get_default_vision_model

        self.requested_model = model or get_default_vision_model()
        self.config = get_models_config()
        self.intelligence = intelligence

        # 1. Attempt lookup in ModelRegistry
        reg_entry = None
        try:
            reg_entry = ModelRegistry.get_instance().get_model(self.requested_model)
            if not reg_entry:
                for entry in ModelRegistry.get_instance().get_all_models():
                    if entry.api_model_name == self.requested_model:
                        reg_entry = entry
                        break
        except Exception:
            pass

        if reg_entry:
            self.provider = reg_entry.provider
            self.exact_model = reg_entry.api_model_name
            self.credential_key = reg_entry.credential_key
            self.key = key or get_credential(self.credential_key) or os.getenv(self.credential_key, "")
        else:
            model_lower = str(self.requested_model).lower()
            if model_lower == "openai":
                self.provider = "openai"
                self.exact_model = self.config.get("openai_image", "gpt-5.6-terra")
                self.key = key or get_credential("OPENAI_KEY") or get_credential("OPENAI_API_KEY")
            elif model_lower == "openai-big":
                self.provider = "openai"
                self.exact_model = self.config.get("openai-big_image", "gpt-5.6-sol")
                self.key = key or get_credential("OPENAI_KEY") or get_credential("OPENAI_API_KEY")
            elif "claude" in model_lower:
                self.provider = "anthropic"
                self.exact_model = self.config.get("claude_image", "claude-sonnet-4-5-20250929") if model_lower == "claude" else self.requested_model
                self.key = key or get_credential("ANTHROPIC_KEY") or get_credential("ANTHROPIC_API_KEY")
            elif "gemini" in model_lower or "google" in model_lower:
                self.provider = "google_genai"
                self.exact_model = self.config.get("gemini_image", "gemini-3.5-flash") if model_lower == "gemini" else self.requested_model
                self.key = key or get_credential("GEMINI_KEY") or get_credential("GOOGLE_API_KEY")
            elif "deepseek" in model_lower:
                self.provider = "deepseek"
                self.exact_model = "deepseek-v4-flash-vision-exp"
                self.key = key or get_credential("DEEPSEEK_API_KEY") or get_credential("DEEPSEEK_KEY")
            elif "cerebras" in model_lower:
                self.provider = "cerebras"
                self.exact_model = self.requested_model
                self.key = key or get_credential("CEREBRAS_KEY")
            elif "grok" in model_lower or "xai" in model_lower:
                self.provider = "xai"
                self.exact_model = self.config.get("grok_image", "grok-4.5") if model_lower == "grok" else self.requested_model
                self.key = key or get_credential("XAI_API_KEY")
            else:
                self.provider = "openai"
                self.exact_model = self.requested_model
                self.key = key or get_credential("OPENAI_KEY") or get_credential("OPENAI_API_KEY")

        if intelligence:
            self.exact_model = self.config.get("openai-big_image", "gpt-5.6-sol")
            self.provider = "openai"

        # Initialize clients
        if self.provider == "anthropic":
            if self.key:
                os.environ["ANTHROPIC_API_KEY"] = str(self.key)
            self.client = Anthropic(api_key=self.key)
        elif self.provider == "deepseek":
            self.client = OpenAI(api_key=self.key, base_url="https://api.deepseek.com")
        elif self.provider == "cerebras":
            self.client = OpenAI(api_key=self.key, base_url="https://api.cerebras.ai/v1")
        elif self.provider == "xai":
            self.client = OpenAI(api_key=self.key, base_url="https://api.xai.com/v1")
        elif self.provider == "google_genai":
            if self.key:
                os.environ["GEMINI_API_KEY"] = str(self.key)
                os.environ["GOOGLE_API_KEY"] = str(self.key)
            self.client = None
        else:
            self.client = OpenAI(api_key=self.key)

    def encode_image(self, image_path):
        with open(image_path, "rb") as image_file:
            return base64.b64encode(image_file.read()).decode('utf-8')

    def gemini_wrapper(self, image_data: str, context: str, image_type="png"):
        """Generates interpretation using Google Gemini."""
        from google import genai
        from google.genai import types
        raw_bytes = base64.b64decode(image_data) if isinstance(image_data, str) else image_data
        client = genai.Client(api_key=self.key)
        response = client.models.generate_content(
            model=self.exact_model,
            contents=[context, types.Part.from_bytes(data=raw_bytes, mime_type=f"image/{image_type}")],
        )
        return response.text if hasattr(response, "text") else str(response)

    def anthropic_wrapper(self, image_data: ByteString, context: str, image_type="png"):
        message = self.client.messages.create(
            model=self.exact_model,
            max_tokens=8192,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": f"image/{image_type}",
                                "data": image_data,
                            },
                        },
                        {
                            "type": "text",
                            "text": context
                        }
                    ],
                }
            ],
        )
        return message

    def get_xai_response(self, context, image_type, image_encoded, api_key, temperature=0.7):
        url = "https://api.x.ai/v1/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}"
        }
        data = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/{image_type};base64,{image_encoded}",
                                "detail": "high"
                            },
                        },
                        {"type": "text", "text": context}
                    ],
                }
            ],
            "model": self.exact_model,
            "stream": False,
            "temperature": temperature
        }
        try:
            response = requests.post(url, headers=headers, json=data)
            response.raise_for_status()
            result = response.json()
            logger.debug(f"AI Response: {result}")
            return result['choices'][0]['message']['content']
        except Exception as e:
            logger.error(f"An error occurred in xAI response: {e}")
            raise

    def get_image_analysis(self, image_encoded: ByteString, context: str, temperature=1, image_type="png") -> str:
        logger.info(f"Using model {self.exact_model} (provider={self.provider}) for image analysis")

        if self.provider == "anthropic":
            response = self.anthropic_wrapper(image_encoded, context, image_type)
            return response.content[0].text
        elif self.provider == "google_genai":
            return self.gemini_wrapper(image_encoded, context, image_type)
        elif self.provider == "xai":
            return self.get_xai_response(context, image_type, image_encoded, self.key, temperature)
        else:
            # OpenAI, DeepSeek, Cerebras (OpenAI compatible)
            response = self.client.chat.completions.create(
                model=self.exact_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": context},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/{image_type};base64,{image_encoded}",
                                    "detail": "high"
                                },
                            },
                        ],
                    }
                ],
                max_completion_tokens=15000,
                temperature=temperature if not "gpt-5" in self.exact_model else 1
            )
            response_to_use = response.choices[0]
            return response_to_use.message.content
