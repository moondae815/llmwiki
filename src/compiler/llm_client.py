import os
import yaml
import json
from openai import OpenAI

class LLMClient:
    def __init__(self, config_path: str = "config/settings.yaml"):
        self.config_path = config_path
        self.config = self._load_config()
        self.client = self._init_client()

    def _load_config(self) -> dict:
        default_config = {
            "provider": "openai",
            "model": "gpt-4o-mini",
            "ollama_url": "http://localhost:11434/v1"
        }
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    user_config = yaml.safe_load(f)
                    if user_config:
                        default_config.update(user_config)
            except Exception:
                pass
        return default_config

    def _init_client(self) -> OpenAI:
        provider = self.config.get("provider", "openai").lower()
        
        # Determine API Key and Base URL
        api_key = os.environ.get("OPENAI_API_KEY")
        base_url = os.environ.get("OPENAI_BASE_URL")
        
        if provider == "ollama":
            base_url = self.config.get("ollama_url", "http://localhost:11434/v1")
            if not api_key:
                api_key = "ollama"  # dummy key
        
        if not api_key:
            api_key = "dummy-key-for-testing"
            
        kwargs = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
            
        return OpenAI(**kwargs)

    def generate_compilation(self, file_content: str, existing_knowledge: list[dict] = None) -> dict:
        model = self.config.get("model", "gpt-4o-mini")
        system_prompt = (
            "You are a wiki compiler. Compile the provided text into the structured wiki format.\n"
            "You MUST respond with a JSON object strictly matching the following schema:\n"
            "{\n"
            '  "action": "CREATE_NEW" | "UPDATE" | "NO_ACTION",\n'
            '  "target_document": "string (Title of the document in CamelCase or Snake_Case without extension)",\n'
            '  "content_to_insert": "string (The compiled markdown content. For CREATE_NEW/UPDATE, start with `# Title` and include relevant content. Exclude frontmatter here as compiler will add it)",\n'
            '  "summary": "string (Short summary of the changes)",\n'
            '  "wiki_links": ["List", "Of", "Wiki", "Link", "Titles", "Extracted", "From", "Text"],\n'
            '  "conflict_detected": true/false,\n'
            '  "conflict_reason": "string (Reason if conflict is detected)"\n'
            "}\n"
            "If conflict_detected is true, explain why in conflict_reason.\n"
            "Review existing knowledge to decide if there are any conflicts or duplicate content."
        )
        
        user_content = f"Compile the following raw document content:\n\n{file_content}"
        if existing_knowledge:
            user_content += "\n\nExisting Knowledge in Wiki:\n" + json.dumps(existing_knowledge, ensure_ascii=False, indent=2)

        response = self.client.chat.completions.create(
            model=model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ]
        )
        
        result_text = response.choices[0].message.content
        return json.loads(result_text)
