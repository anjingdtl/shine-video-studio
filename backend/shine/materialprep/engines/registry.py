from shine.materialprep.engines import moss_krea2, qwen21

ENGINE_QWEN_2_1 = qwen21.SPEC.engine_id
ENGINE_MOSS_KREA2 = moss_krea2.SPEC.engine_id
ENGINES = {spec.engine_id: spec for spec in (qwen21.SPEC, moss_krea2.SPEC)}
