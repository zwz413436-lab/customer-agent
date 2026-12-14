"""Read local XLM-RoBERTa weights without Windows memory-mapped torch storage."""
from pathlib import Path


def restore_standard_buffers(model):
    import torch
    for name,buffer in list(model.named_buffers()):
        if not buffer.is_meta:
            continue
        owner_name,_,field=name.rpartition('.')
        owner=model.get_submodule(owner_name) if owner_name else model
        if field=='position_ids' and buffer.ndim==2 and buffer.shape[0]==1:
            value=torch.arange(buffer.shape[-1],dtype=buffer.dtype).expand(buffer.shape)
        elif field=='token_type_ids':
            value=torch.zeros(buffer.shape,dtype=buffer.dtype)
        else:
            raise ValueError('unsupported_meta_buffer:'+name)
        setattr(owner,field,value)


def load_local_reranker(path,model_factory):
    import torch
    from safetensors import safe_open
    from transformers import AutoConfig
    path=Path(path)
    config=AutoConfig.from_pretrained(path,local_files_only=True)
    if config.model_type!='xlm-roberta':
        raise ValueError('pread_loader_requires_xlm_roberta')
    # Copy one tensor at a time; do not buffer a second complete 2GB file.
    state={}
    with safe_open(str(path/'model.safetensors'),framework='numpy',backend='pread') as weights:
        for name in weights.keys():
            state[name]=torch.from_numpy(weights.get_tensor(name).copy())
    with torch.device('meta'):
        model=model_factory.from_config(config)
    model.load_state_dict(state,strict=True,assign=True)
    restore_standard_buffers(model)
    if any(t.is_meta for t in model.parameters()):
        raise ValueError('unloaded_meta_parameter')
    return model
