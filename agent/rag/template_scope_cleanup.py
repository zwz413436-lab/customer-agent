"""Remove assigned SKU bindings; retain source-derived operation constraints."""
import copy
from .candidate_evaluation import source_constraints

SINGLE_ZONE={'s-047','s-048','s-051','s-052','s-054','s-055','s-057','s-060','s-061'}
DUAL_ZONE={'s-049','s-050','s-053','s-056','s-058','s-059','s-062','s-063','s-064'}

def clear_template_skus(payload):
    row=copy.deepcopy(payload)
    constraints=source_constraints(row)
    if row.get('record_id') in SINGLE_ZONE:
        constraints.setdefault('power_w',[60,100])
        constraints['evidence']='source_sheet_60-100w_left_region'
    if row.get('record_id') in DUAL_ZONE:
        constraints.setdefault('zones',2)
        constraints['evidence']='source_sheet_dual_zone_region'
    row['sku_ids']=[]
    confirmation=row.setdefault('scope_confirmation',{})
    for key in ('sku_ids','skus','allowed_skus','required_skus'):
        if key in confirmation:confirmation[key]=[]
    if confirmation.get('kind')=='explicit_sku':confirmation['kind']='general_technical'
    row['product_constraints']=constraints
    row['sku_binding_policy']='removed_by_user_20261122_source_constraints_retained'
    return row
