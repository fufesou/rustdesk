"""Hosted Windows measurements indexed by the tested product source."""

WIN32_XOR_EVIDENCE = {
    "baa5cf583f0390c9aac62f3d213738d84099969a": {
        "test_commit": "c8b3cbee43f5f99f36fb43956182fe8d31c5b494",
        "runner": "windows-2022",
        "runner_image": "win22",
        "runner_image_version": "20261129.381.1",
        "artifact_url": "https://github.com/fufesou/rustdesk/actions/runs/48742080516/artifacts/16501059382",
        "assertions": {"size": [34, 34], "hotspot": [18, 10]},
    },
    "9a2c50dca00bcca3f84e607a7bd0e280a7c68337": {
        "test_commit": "efca74657635ce2c6ac58c08a1f2ea800871247d",
        "runner": "windows-2022",
        "runner_image": "win22",
        "runner_image_version": "20261129.381.1",
        "artifact_url": "https://github.com/fufesou/rustdesk/actions/runs/48767266859/artifacts/16518421182",
        "assertions": {"size": [34, 34], "hotspot": [18, 10]},
    },
    "d09e6034aa6bc6707ec6fd01cab5b183195eef32": {
        "test_commit": "e6bb9bc4ba253cb94739bc336fceddf15fac61bb",
        "runner": "windows-2022",
        "runner_image": "win22",
        "runner_image_version": "20261207.389.1",
        "artifact_url": "https://github.com/fufesou/rustdesk/actions/runs/48975301155/artifacts/16619550000",
        "assertions": {"size": [34, 34], "hotspot": [18, 10]},
    },
    "ea7ecddc989b2c48e883e5d564c42eaf47868da8": {
        "test_commit": "fcc83d9de3afaddb2e042311b9691a6e1747f36d",
        "runner": "windows-2022",
        "runner_image": "win22",
        "runner_image_version": "20261213.394.1",
        "artifact_url": "https://github.com/fufesou/rustdesk/actions/runs/50044996076/artifacts/17117010363",
        "assertions": {"size": [34, 34], "hotspot": [18, 10]},
    },
}

WIN32_XOR_SESSION_EVIDENCE = {
    "9a2c50dca00bcca3f84e607a7bd0e280a7c68337": {
        "test_commit": "8ecfc4df940c374a258691e53fab035ffaf6feb9",
        "runner": "windows-2022",
        "runner_image": "win22",
        "runner_image_version": "20261207.389.1",
        "artifact_url": "https://github.com/fufesou/rustdesk/actions/runs/48810385961/artifacts/16536016869",
        "controller": "protocol-fixture",
        "host_sha256": "8cdb3b576ff5e05210782a09f2a4dcb5548ce6493d4bfa93aabbac366188c981",
        "assertions": {"size": [34, 34], "hotspot": [18, 10], "click_offset": [-1, -1]},
    },
    "d09e6034aa6bc6707ec6fd01cab5b183195eef32": {
        "test_commit": "7b7573e0f18f89352aad1f6c2a94906a5aa185f3",
        "runner": "windows-2022",
        "runner_image": "win22",
        "runner_image_version": "20261207.389.1",
        "artifact_url": "https://github.com/fufesou/rustdesk/actions/runs/48979920669/artifacts/16619725753",
        "controller": "protocol-fixture",
        "host_sha256": "bf33c7be360be9804156fd07c87be5ae1deafe1420c4883d51a3655263d993f6",
        "assertions": {"size": [34, 34], "hotspot": [18, 10], "click_offset": [-1, -1]},
    },
    "ea7ecddc989b2c48e883e5d564c42eaf47868da8": {
        "test_commit": "68564ae21963832295e8476928e44950b3b18917",
        "runner": "windows-2022",
        "runner_image": "win22",
        "runner_image_version": "20261213.394.1",
        "artifact_url": "https://github.com/fufesou/rustdesk/actions/runs/50056031423/artifacts/17119255354",
        "controller": "protocol-fixture",
        "host_sha256": "d34ceafd5c1d8d384c783741b64a0ff2b4f365fee31618f3946d7dc343a6b22c",
        "assertions": {"size": [34, 34], "hotspot": [18, 10], "click_offset": [-1, -1]},
    },
}
