"""Deterministic, offline evaluation of workflow policy profiles.

The evaluator receives node class names, a tool name, and a profile. It returns
a :class:`PolicyDecision` and never performs I/O, so it can be called from the
submission path, middleware, or tests without a live ComfyUI client.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Decision = Literal["allow", "deny", "require_approval"]

# First-party ComfyUI cloud API nodes that send prompts/images to paid
# third-party services. Kept here because policy evaluation needs to know which
# classes incur spend when a profile's ``allow_paid_nodes`` is false.
PAID_NODE_CLASSES: list[str] = [
    # Network egress / billable — first-party ComfyUI cloud API nodes (PR #9129).
    # These send user prompts/images to paid third-party services from the
    # ComfyUI host, incurring real monetary cost. Refresh from
    # comfy/api_nodes/ when ComfyUI core adds new vendors.
    # BFL (Black Forest Labs / Flux)
    "FluxProUltraImageNode",
    "FluxProExpandNode",
    "FluxProFillNode",
    "FluxEraseNode",
    "FluxVTONode",
    "Flux2ImageNode",
    "Flux3TextToVideoNode",
    "Flux3ImageToVideoNode",
    "Flux3VideoContinuationNode",
    # Gemini (Google)
    "GeminiNode",
    "GeminiNodeV2",
    "GeminiInputFiles",
    "GeminiImageNode",
    "GeminiImage2Node",
    "GeminiNanoBanana2",
    "GeminiNanoBanana2V2",
    "GeminiVideoOmni",
    # Ideogram
    "IdeogramV3",
    "IdeogramV4",
    "IdeogramPImage",
    # Kling
    "KlingTextToVideoNode",
    "KlingOmniProTextToVideoNode",
    "KlingOmniProFirstLastFrameNode",
    "KlingOmniProImageToVideoNode",
    "KlingOmniProVideoToVideoNode",
    "KlingOmniProEditVideoNode",
    "KlingOmniProImageNode",
    "KlingImage2VideoNode",
    "KlingStartEndFrameNode",
    "KlingVideoExtendNode",
    "KlingLipSyncAudioToVideoNode",
    "KlingLipSyncTextToVideoNode",
    "KlingImageGenerationNode",
    "KlingTextToVideoWithAudio",
    "KlingImageToVideoWithAudio",
    "KlingMotionControl",
    "KlingVideoNode",
    "KlingFirstLastFrameNode",
    "KlingAvatarNode",
    # Luma
    "LumaReferenceNode",
    "LumaConceptsNode",
    "LumaImageNode",
    "LumaImageModifyNode",
    "LumaVideoNode",
    "LumaImageToVideoNode",
    "LumaImageNode2",
    "LumaImageEditNode2",
    "LumaRay32TextToVideoNode",
    "LumaRay32ImageToVideoNode",
    "LumaRay32KeyframeNode",
    "LumaRay32KeyframesToVideoNode",
    "LumaRay32VideoEditNode",
    "LumaRay32VideoReframeNode",
    "LumaRay32ExtendVideoNode",
    # Minimax
    "MinimaxTextToVideoNode",
    "MinimaxImageToVideoNode",
    "MinimaxSubjectToVideoNode",
    "MinimaxHailuoVideoNode",
    "MinimaxHailuo03TextToVideoNode",
    "MinimaxHailuo03FirstLastFrameNode",
    "MinimaxHailuo03ReferenceNode",
    # Moonvalley
    "MoonvalleyImg2VideoNode",
    "MoonvalleyTxt2VideoNode",
    "MoonvalleyVideo2VideoNode",
    # OpenAI
    "OpenAIDalle2",
    "OpenAIDalle3",
    "OpenAIGPTImage1",
    "OpenAIGPTImageNodeV2",
    "OpenAIChatNode",
    "OpenAIInputFiles",
    "OpenAIChatConfig",
    # Pika
    "PikaImageToVideoNode2_2",
    "PikaTextToVideoNode2_2",
    "PikaScenesV2_2",
    "Pikadditions",
    "Pikaswaps",
    "Pikaffects",
    "PikaStartEndFrameNode2_2",
    # PixVerse
    "PixverseTemplateNode",
    "PixverseTextToVideoNode",
    "PixverseImageToVideoNode",
    "PixverseTransitionVideoNode",
    # Recraft
    "RecraftColorRGB",
    "RecraftControls",
    "RecraftStyleV3RealisticImage",
    "RecraftStyleV3DigitalIllustration",
    "RecraftStyleV3VectorIllustrationNode",
    "RecraftStyleV3LogoRaster",
    "RecraftStyleV3InfiniteStyleLibrary",
    "RecraftCreateStyleNode",
    "RecraftTextToImageNode",
    "RecraftImageToImageNode",
    "RecraftImageInpaintingNode",
    "RecraftTextToVectorNode",
    "RecraftVectorizeImageNode",
    "RecraftReplaceBackgroundNode",
    "RecraftRemoveBackgroundNode",
    "RecraftCrispUpscaleNode",
    "RecraftCreativeUpscaleNode",
    "RecraftV4TextToImageNode",
    "RecraftV4TextToVectorNode",
    # Rodin (3D generation)
    "Rodin3D_Regular",
    "Rodin3D_Detail",
    "Rodin3D_Smooth",
    "Rodin3D_Sketch",
    "Rodin3D_Gen2",
    "Rodin3D_Gen25_Image",
    "Rodin3D_Gen25_Text",
    # Runway
    "RunwayImageToVideoNodeGen3a",
    "RunwayImageToVideoNodeGen4",
    "RunwayFirstLastFrameNode",
    "RunwayTextToImageNode",
    "RunwayAleph2KeyframeNode",
    "RunwayAleph2PromptImageNode",
    "RunwayAleph2VideoToVideoNode",
    # Stability AI
    "StabilityStableImageUltraNode",
    "StabilityStableImageSD_3_5Node",
    "StabilityUpscaleConservativeNode",
    "StabilityUpscaleCreativeNode",
    "StabilityUpscaleFastNode",
    # Tripo (3D generation)
    "TripoTextToModelNode",
    "TripoImageToModelNode",
    "TripoMultiviewToModelNode",
    "TripoTextureNode",
    "TripoRefineNode",
    "TripoRigNode",
    "TripoRetargetNode",
    "TripoConversionNode",
    "TripoImportModelNode",
    "TripoP1TextToModelNode",
    "TripoP1ImageToModelNode",
    "TripoP1MultiviewToModelNode",
    # Veo2 / Veo3 (Google)
    "VeoVideoGenerationNode",
    "Veo3VideoGenerationNode",
    "Veo3FirstLastFrameNode",
]

_PAID_NODE_CLASS_SET = frozenset(PAID_NODE_CLASSES)

# Request-scoped state key under which PolicyMiddleware publishes the active
# profile name. The generation path reads it to evaluate against the profile
# bound to the selected target.
POLICY_PROFILE_STATE_KEY = "policy_profile"


class PolicyProfile(BaseModel):
    """A named policy that can be bound to an execution target."""

    model_config = ConfigDict(frozen=True)

    name: str = ""
    mode: Literal["audit", "enforce"] = "audit"
    allowed_nodes: list[str] = Field(default_factory=list)
    denied_nodes: list[str] = Field(default_factory=list)
    require_approval_nodes: list[str] = Field(default_factory=list)
    allow_paid_nodes: bool = False
    max_upload_size_mb: int = Field(default=50, ge=1, le=500)

    @field_validator("max_upload_size_mb")
    @classmethod
    def validate_max_upload_size(cls, v: int) -> int:
        if v < 1:
            raise ValueError("max_upload_size_mb must be at least 1")
        if v > 500:
            raise ValueError("max_upload_size_mb must not exceed 500")
        return v


class PolicyDecision(BaseModel):
    """The result of evaluating a submission against one policy profile.

    ``rule`` is a stable identifier for the rule that decided the outcome, for
    example ``denied_node:Terminal`` or ``not_allowed_node:SaveImage``.
    """

    model_config = ConfigDict(frozen=True)

    decision: Decision
    profile: str
    rule: str
    node_types: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PolicyEngine:
    """Pure evaluator for :class:`PolicyProfile` rules.

    Pass a profile explicitly for a single evaluation, or construct the engine
    with a profile map and rely on ``default_profile`` for the implicit target.
    """

    def __init__(
        self,
        profiles: dict[str, PolicyProfile] | None = None,
        default_profile: str = "default",
    ) -> None:
        self._profiles = dict(profiles or {})
        self._default_profile = default_profile
        if self._profiles and default_profile not in self._profiles:
            raise ValueError(
                f"default_profile {default_profile!r} is not in profiles: {sorted(self._profiles)}"
            )

    def profile_for(self, name: str | None) -> PolicyProfile:
        """Resolve a profile name, falling back to the configured default.

        Unknown names (for example a target that points at a profile this
        server does not configure) fall back to ``default_profile`` so a
        partial config keeps the pre-targets behaviour. Only a missing default
        raises.
        """
        if name:
            profile = self._profiles.get(name)
            if profile is not None:
                return profile
        profile = self._profiles.get(self._default_profile)
        if profile is None:
            raise ValueError(
                f"profile {name!r} is not configured and default_profile "
                f"{self._default_profile!r} is not configured"
            )
        return profile

    def evaluate(
        self,
        node_types: list[str],
        tool: str,
        profile: PolicyProfile | None = None,
    ) -> PolicyDecision:
        """Evaluate ``node_types`` and return an allow/deny/approval decision.

        In ``audit`` mode a would-be deny or approval is downgraded to
        ``allow`` and explained in ``warnings`` so legacy configurations keep
        their non-blocking behaviour. In ``enforce`` mode the decision is
        returned unchanged. Precedence is denied > paid > approval > allowlist.
        """
        if profile is None:
            profile = self._profiles.get(self._default_profile)
            if profile is None:
                raise ValueError(
                    f"profile was not supplied and default_profile "
                    f"{self._default_profile!r} is not configured"
                )

        nodes = list(dict.fromkeys(node_types))
        decision, rule, warnings = _decide(nodes, tool, profile)

        if profile.mode == "audit" and decision != "allow":
            warnings.append(
                f"audit mode: {rule} would {decision} for {tool or 'submission'}; not blocking"
            )
            decision = "allow"

        return PolicyDecision(
            decision=decision,
            profile=profile.name or self._default_profile,
            rule=rule,
            node_types=nodes,
            warnings=warnings,
        )


def _decide(
    nodes: list[str],
    tool: str,
    profile: PolicyProfile,
) -> tuple[Decision, str, list[str]]:
    """Return the effective decision before the profile mode is applied."""
    denied_nodes = set(profile.denied_nodes)
    for node in nodes:
        if node in denied_nodes:
            return (
                "deny",
                f"denied_node:{node}",
                [f"node type {node!r} is denied by profile {profile.name!r}"],
            )

    if not profile.allow_paid_nodes:
        for node in nodes:
            if node in _PAID_NODE_CLASS_SET:
                return (
                    "deny",
                    f"paid_node:{node}",
                    [
                        f"node type {node!r} may incur third-party spend and "
                        f"profile {profile.name!r} does not allow paid nodes"
                    ],
                )

    approval_nodes = set(profile.require_approval_nodes)
    for node in nodes:
        if node in approval_nodes:
            return (
                "require_approval",
                f"require_approval_node:{node}",
                [f"node type {node!r} requires approval by profile {profile.name!r}"],
            )

    if profile.allowed_nodes:
        allowed_nodes = set(profile.allowed_nodes)
        for node in nodes:
            if node not in allowed_nodes:
                return (
                    "deny",
                    f"not_allowed_node:{node}",
                    [f"node type {node!r} is not in profile {profile.name!r} allowlist"],
                )

    return "allow", "default_allow", []
