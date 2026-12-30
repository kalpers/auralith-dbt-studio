select id, trim(name) as name, upper(state) as state
from {{ ref('customers') }}
