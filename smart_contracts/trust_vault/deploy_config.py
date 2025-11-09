import logging

import algokit_utils

logger = logging.getLogger(__name__)


# define deployment behaviour based on supplied app spec
def deploy() -> None:
    from smart_contracts.artifacts.trust_vault.trust_vault_client import (
        TrustVaultFactory,
    )

    algorand = algokit_utils.AlgorandClient.from_environment()
    deployer_ = algorand.account.from_environment("DEPLOYER")

    factory = algorand.client.get_typed_app_factory(
        TrustVaultFactory, default_sender=deployer_.address
    )

    app_client, result = factory.deploy(
        on_update=algokit_utils.OnUpdate.AppendApp,
        on_schema_break=algokit_utils.OnSchemaBreak.AppendApp,
    )

    if result.operation_performed in [
        algokit_utils.OperationPerformed.Create,
        algokit_utils.OperationPerformed.Replace,
    ]:
        # Fund the contract account with minimum balance for box storage
        # The contract uses BoxMaps to store vault_balances and vault_owners
        # Each box requires ~3,000 microAlgos MBR (2,500 base + ~500 for 40 bytes)
        # This initial funding covers the base account MBR and provides buffer for initial box creation
        algorand.send.payment(
            algokit_utils.PaymentParams(
                amount=algokit_utils.AlgoAmount(micro_algo=500000),  # 0.5 ALGO for MBR
                sender=deployer_.address,
                receiver=app_client.app_address,
            )
        )
        logger.info(
            f"Deployed Trust Vault contract {app_client.app_name} "
            f"({app_client.app_id}) at {app_client.app_address}"
        )
    else:
        logger.info(
            f"Trust Vault contract {app_client.app_name} "
            f"({app_client.app_id}) already deployed"
        )