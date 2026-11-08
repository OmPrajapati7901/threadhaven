"""The model-side type the loop depends on and providers implement (ADR-0005).

The loop calls a LangChain ``BaseChatModel``; vendor exception types stay in providers behind
``classify_error``, which maps a failure to the ``ProviderError`` contract, or to ``None`` when
it is not a provider failure (the loop then fails the run as internal).
"""

from collections.abc import Callable

from threadhaven_contracts.model_io import ProviderError

type ClassifyError = Callable[[BaseException], ProviderError | None]
