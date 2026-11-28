from patient_sim.contracts import FallbackRequest, FallbackResponse


class StubFallback:
    """Test double for the external LLM layer (implemented by another team). Never produces clinical content."""

    def generate_patient_fallback(self, request: FallbackRequest) -> FallbackResponse:
        return FallbackResponse(reply_text="I'm not sure how to answer that.")
