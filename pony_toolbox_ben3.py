"""BEN3 background matting model.

Architecture derived from PramaLLC/BEN3 and wanaigc's ComfyUI adapter.
Both upstream projects are provided under the MIT License.
"""

from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors.torch import load_file
from transformers import DINOv3ViTConfig, DINOv3ViTModel


class BaseDPTSegmentation(nn.Module):
    def __init__(
        self,
        num_classes=1,
        num_outputs=3,
        encoder_name="facebook/dinov3-vitb16-pretrain-lvd1689m",
        features=256,
        out_channels=None,
        use_bn=True,
        use_clstoken=False,
    ):
        super().__init__()
        self.patch_size = 16
        self.encoder_name = encoder_name
        if encoder_name != "facebook/dinov3-vitb16-pretrain-lvd1689m":
            raise ValueError(f"Unsupported BEN3 encoder: {encoder_name}")

        encoder_config = DINOv3ViTConfig(
            patch_size=16,
            hidden_size=768,
            intermediate_size=3072,
            num_hidden_layers=12,
            num_attention_heads=12,
            hidden_act="gelu",
            attention_dropout=0.0,
            initializer_range=0.02,
            layer_norm_eps=1e-5,
            rope_theta=100.0,
            image_size=224,
            num_channels=3,
            query_bias=True,
            key_bias=False,
            value_bias=True,
            proj_bias=True,
            mlp_bias=True,
            layerscale_value=1.0,
            drop_path_rate=0.0,
            use_gated_mlp=False,
            num_register_tokens=4,
            pos_embed_shift=None,
            pos_embed_jitter=None,
            pos_embed_rescale=2.0,
        )
        self.encoder = DINOv3ViTModel(encoder_config)
        self.intermediate_layer_idx = {
            encoder_name: [2, 5, 8, 11],
        }
        self.n_register_tokens = getattr(
            self.encoder.config,
            "num_register_tokens",
            4,
        )
        self.seg_head = self._create_segmentation_head(
            nclass=num_classes,
            num_outputs=num_outputs,
            in_channels=self.encoder.config.hidden_size,
            features=features,
            use_bn=use_bn,
            out_channels=out_channels or [256, 512, 1024, 1024],
            use_clstoken=use_clstoken,
            patch_size=self.patch_size,
        )

    def _create_segmentation_head(self, **kwargs):
        raise NotImplementedError

    def extract_intermediate_features(self, x):
        layer_indices = self.intermediate_layer_idx.get(
            self.encoder_name,
            [2, 5, 8, 11],
        )
        outputs = self.encoder(
            pixel_values=x,
            output_hidden_states=True,
            return_dict=True,
        )
        features = []
        for layer_idx in layer_indices:
            hidden_state = outputs.hidden_states[layer_idx]
            if self.seg_head.use_clstoken:
                features.append(
                    (
                        hidden_state[:, 1 + self.n_register_tokens :],
                        hidden_state[:, 0],
                    )
                )
            else:
                features.append(
                    (hidden_state[:, 1 + self.n_register_tokens :],)
                )
        return features


class DPTSegmentation(BaseDPTSegmentation):
    def _create_segmentation_head(self, **kwargs):
        return DPTSegmentationHead(**kwargs)

    def forward(self, x):
        height, width = x.shape[-2:]
        features = self.extract_intermediate_features(x)
        return self.seg_head(
            features,
            height // 16,
            width // 16,
        )


class BaseDPTSegmentationHead(nn.Module):
    def __init__(
        self,
        nclass,
        in_channels,
        num_outputs=3,
        features=256,
        use_bn=False,
        out_channels=None,
        use_clstoken=False,
        patch_size=16,
    ):
        super().__init__()
        self.nclass = nclass
        self.patch_size = patch_size
        self.use_clstoken = use_clstoken
        out_channels = out_channels or [256, 512, 1024, 1024]

        self.projects = nn.ModuleList(
            [
                nn.Conv2d(in_channels, out_channels_, 1)
                for out_channels_ in out_channels
            ]
        )
        self.resize_layers = nn.ModuleList(
            [
                nn.ConvTranspose2d(
                    out_channels[0],
                    out_channels[0],
                    kernel_size=4,
                    stride=4,
                ),
                nn.ConvTranspose2d(
                    out_channels[1],
                    out_channels[1],
                    kernel_size=2,
                    stride=2,
                ),
                nn.Identity(),
                nn.Conv2d(
                    out_channels[3],
                    out_channels[3],
                    kernel_size=3,
                    stride=2,
                    padding=1,
                ),
            ]
        )
        if use_clstoken:
            self.readout_projects = nn.ModuleList(
                [
                    nn.Sequential(
                        nn.Linear(2 * in_channels, in_channels),
                        nn.GELU(),
                    )
                    for _ in range(4)
                ]
            )
        else:
            self.readout_projects = None

        self.scratch = _make_scratch(out_channels, features)
        self.scratch.refinenet1 = _make_fusion_block(features, use_bn)
        self.scratch.refinenet2 = _make_fusion_block(features, use_bn)
        self.scratch.refinenet3 = _make_fusion_block(features, use_bn)
        self.scratch.refinenet4 = _make_fusion_block(features, use_bn)
        self.mask_head = MultiMaskHead(
            features,
            num_outputs,
            inter_features=32,
        )
        self.classifier_head = nn.Sequential(
            nn.AdaptiveAvgPool2d(1),
            nn.Flatten(),
            nn.Linear(features, 64),
            nn.ReLU(True),
            nn.Linear(64, num_outputs),
        )

    def process_encoder_features(self, out_features, patch_h, patch_w):
        processed_features = []
        for index, feature_tuple in enumerate(out_features):
            if self.use_clstoken:
                patch_tokens, cls_token = feature_tuple
                readout = cls_token.unsqueeze(1).expand_as(patch_tokens)
                x = self.readout_projects[index](
                    torch.cat((patch_tokens, readout), -1)
                )
            else:
                x = feature_tuple[0]
            x = x.permute(0, 2, 1).reshape(
                x.shape[0],
                x.shape[-1],
                patch_h,
                patch_w,
            )
            x = self.resize_layers[index](self.projects[index](x))
            processed_features.append(x)
        return processed_features


class DPTSegmentationHead(BaseDPTSegmentationHead):
    def forward(self, out_features, patch_h, patch_w):
        processed = self.process_encoder_features(
            out_features,
            patch_h,
            patch_w,
        )
        layer_1 = self.scratch.layer1_rn(processed[0])
        layer_2 = self.scratch.layer2_rn(processed[1])
        layer_3 = self.scratch.layer3_rn(processed[2])
        layer_4 = self.scratch.layer4_rn(processed[3])
        path_4 = self.scratch.refinenet4(layer_4, size=layer_3.shape[2:])
        path_3 = self.scratch.refinenet3(path_4, layer_3, size=layer_2.shape[2:])
        path_2 = self.scratch.refinenet2(path_3, layer_2, size=layer_1.shape[2:])
        path_1 = self.scratch.refinenet1(path_2, layer_1)
        classifier = self.classifier_head(path_1)
        masks = self.mask_head(
            path_1,
            (
                int(patch_h * self.patch_size),
                int(patch_w * self.patch_size),
            ),
        )
        return masks, classifier


def _make_scratch(in_shape, out_shape):
    scratch = nn.Module()
    scratch.layer1_rn = nn.Conv2d(
        in_shape[0],
        out_shape,
        kernel_size=3,
        padding=1,
        bias=False,
    )
    scratch.layer2_rn = nn.Conv2d(
        in_shape[1],
        out_shape,
        kernel_size=3,
        padding=1,
        bias=False,
    )
    scratch.layer3_rn = nn.Conv2d(
        in_shape[2],
        out_shape,
        kernel_size=3,
        padding=1,
        bias=False,
    )
    scratch.layer4_rn = nn.Conv2d(
        in_shape[3],
        out_shape,
        kernel_size=3,
        padding=1,
        bias=False,
    )
    return scratch


class ResidualConvUnit(nn.Module):
    def __init__(self, features, use_bn):
        super().__init__()
        self.conv1 = nn.Conv2d(
            features,
            features,
            kernel_size=3,
            padding=1,
        )
        self.conv2 = nn.Conv2d(
            features,
            features,
            kernel_size=3,
            padding=1,
        )
        self.bn1 = nn.BatchNorm2d(features) if use_bn else None
        self.bn2 = nn.BatchNorm2d(features) if use_bn else None
        self.activation = nn.ReLU(False)

    def forward(self, x):
        out = self.conv1(self.activation(x))
        if self.bn1 is not None:
            out = self.bn1(out)
        out = self.conv2(self.activation(out))
        if self.bn2 is not None:
            out = self.bn2(out)
        return out + x


class FeatureFusionBlock(nn.Module):
    def __init__(self, features, use_bn):
        super().__init__()
        self.out_conv = nn.Conv2d(features, features, kernel_size=1)
        self.resConfUnit1 = ResidualConvUnit(features, use_bn)
        self.resConfUnit2 = ResidualConvUnit(features, use_bn)

    def forward(self, *inputs, size=None):
        output = inputs[0]
        if len(inputs) == 2:
            output = output + self.resConfUnit1(inputs[1])
        output = self.resConfUnit2(output)
        output = F.interpolate(
            output,
            **({"size": size} if size is not None else {"scale_factor": 2}),
            mode="bilinear",
            align_corners=False,
        )
        return self.out_conv(output)


def _make_fusion_block(features, use_bn):
    return FeatureFusionBlock(features, use_bn)


class MultiMaskHead(nn.Module):
    def __init__(self, in_features, n_masks, inter_features=32):
        super().__init__()
        self.output_conv1 = nn.Conv2d(
            in_features,
            in_features // 2,
            kernel_size=3,
            padding=1,
        )
        self.upsample_2x = nn.Sequential(
            nn.ConvTranspose2d(
                in_features // 2,
                inter_features * 2,
                kernel_size=4,
                stride=2,
                padding=1,
            ),
            nn.ReLU(inplace=True),
            nn.Conv2d(
                inter_features * 2,
                inter_features * 2,
                kernel_size=3,
                padding=1,
            ),
            nn.ReLU(inplace=True),
        )
        self.mask_heads = nn.ModuleList(
            [
                nn.Sequential(
                    nn.Conv2d(
                        inter_features * 2,
                        inter_features,
                        kernel_size=3,
                        padding=1,
                    ),
                    nn.ReLU(inplace=True),
                    nn.Conv2d(inter_features, 1, kernel_size=1),
                )
                for _ in range(n_masks)
            ]
        )

    def forward(self, x, target_size):
        feature = self.upsample_2x(self.output_conv1(x))
        feature = F.interpolate(
            feature,
            size=target_size,
            mode="bilinear",
            align_corners=False,
        )
        return torch.cat(
            [head(feature) for head in self.mask_heads],
            dim=1,
        )


def _remap_encoder_keys(state_dict, target):
    remapped = {}
    for key, value in state_dict.items():
        if key in target:
            remapped[key] = value
            continue
        if (
            key.startswith("encoder.")
            and "encoder.model." + key[len("encoder.") :] in target
        ):
            remapped["encoder.model." + key[len("encoder.") :]] = value
            continue
        if (
            key.startswith("encoder.model.")
            and "encoder." + key[len("encoder.model.") :] in target
        ):
            remapped["encoder." + key[len("encoder.model.") :]] = value
            continue
        remapped[key] = value
    return remapped


class BEN3Model(nn.Module):
    input_size = 1024

    def __init__(self, checkpoint_path):
        super().__init__()
        self.segmentation = DPTSegmentation()
        state_dict = load_file(str(checkpoint_path), device="cpu")
        target = self.segmentation.state_dict()
        self.segmentation.load_state_dict(
            _remap_encoder_keys(state_dict, target),
            strict=True,
        )
        self.register_buffer(
            "_imagenet_mean",
            torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1),
            persistent=False,
        )
        self.register_buffer(
            "_imagenet_std",
            torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1),
            persistent=False,
        )

    def forward(self, image_batch):
        image_batch = image_batch.to(device=self._imagenet_mean.device)
        normalized = (
            image_batch - self._imagenet_mean.float()
        ) / self._imagenet_std.float()
        use_autocast = (
            image_batch.device.type == "cuda"
            and self.segmentation.encoder.embeddings.cls_token.dtype
            == torch.float16
        )
        with torch.autocast(
            device_type="cuda",
            dtype=torch.float16,
            enabled=use_autocast,
        ):
            masks, classifier = self.segmentation(normalized)
            masks = torch.sigmoid(masks)
            indices = classifier.argmax(dim=1)
            batch = torch.arange(masks.shape[0], device=masks.device)
            return masks[batch, indices]
