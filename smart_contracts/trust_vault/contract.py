from algopy import ARC4Contract, Account, UInt64, BoxMap, GlobalState, LocalState, Global, Txn, itxn, gtxn
from algopy.arc4 import abimethod

# Constants for time limits (in seconds) - 3 months and 1 year
MIN_HEARTBEAT_INTERVAL_SECONDS = 7776000  # 90 days * 24 * 60 * 60
MAX_HEARTBEAT_INTERVAL_SECONDS = 31536000  # 365 days * 24 * 60 * 60


class TrustVault(ARC4Contract):
    """
    Trust Vault - A decentralized vault system for fund inheritance.
    
    Roles:
    - Vault User: Locks funds in a vault, sets up heir, sends heartbeats (must opt-in)
    - Heir: Inherits funds after vault user's inactivity period (no opt-in required)
    
    Storage Strategy:
    - Local State: Vault configuration (heir, interval, last heartbeat) - per vault owner
    - Box Storage: Vault balances and vault owners tracking - no opt-in required
    - Global State: Application-level counters (total vaults)
    """

    def __init__(self) -> None:
        # Global State: Application-level data
        # Total number of active vaults
        self.total_vaults = GlobalState(UInt64, key="total_vaults")
        
        # Local State: Per-vault-owner data (requires opt-in)
        # These are stored in the vault owner's local state when they opt-in
        self.heir = LocalState(Account, key="heir")  # Heir address
        self.heartbeat_interval = LocalState(UInt64, key="interval")  # Inactivity period in seconds
        self.last_heartbeat = LocalState(UInt64, key="last_hb")  # Last heartbeat timestamp
        
        # Box Storage: Vault balances (no opt-in required)
        # Key: Vault owner account, Value: Balance in microAlgos
        self.vault_balances = BoxMap(Account, UInt64, key_prefix=b"balance_")
        
        # Box Storage: Track vault owners (to check if vault exists without opt-in)
        # Key: Vault owner account, Value: Boolean flag (1 = exists, 0 = doesn't exist)
        # This allows us to check if a vault exists even if the account hasn't opted in yet
        self.vault_owners = BoxMap(Account, UInt64, key_prefix=b"owner_")

    @abimethod(allow_actions=["OptIn"])
    def opt_in(self) -> None:
        """
        --- THIS IS THE OPT-IN METHOD ---

        Allows a user to opt-in to this contract.
        This creates their local state and initializes it.
        
        A user's wallet must send an ApplicationOptInTransaction
        to call this specific method.
        """
        # Txn.sender is the account that is opting in
        sender = Txn.sender
        
        # Initialize their local state.
        # We must set an initial value for all LocalState variables.
        
        # We set the heir to the sender's own address as a
        # safe default. They must call another method to set the real heir.
        self.heir[sender] = sender
        
        # Set the initial heartbeat to the current time
        self.last_heartbeat[sender] = Global.latest_timestamp

        # Set the initial heartbeat interval
        self.heartbeat_interval[sender] = Global.latest_timestamp

    @abimethod()
    def setup_vault(
        self,
        heir: Account,
        heartbeat_interval: UInt64,
    ) -> None:
        """
        Set up a vault with an heir address.
        Vault User must opt-in to the application first (creates local state).
        Initial deposit can be made via payment transaction in the same group or separately.
        
        Args:
            heir: The trusted address (Heir) that will inherit funds after inactivity period
            heartbeat_interval: Time in seconds before funds can be claimed (3 months to 1 year)
        """
        # Validate heartbeat interval is within allowed range (3 months to 1 year)
        assert heartbeat_interval >= UInt64(MIN_HEARTBEAT_INTERVAL_SECONDS), "Heartbeat interval too short (min 3 months)"
        assert heartbeat_interval <= UInt64(MAX_HEARTBEAT_INTERVAL_SECONDS), "Heartbeat interval too long (max 1 year)"
        
        vault_owner = Txn.sender

        # Critical: Vault owner cannot be their own heir
        assert vault_owner != heir, "Vault owner cannot be their own heir"
        
        # Verify vault doesn't already exist by checking vault_owners BoxMap
        assert vault_owner not in self.vault_owners, "Vault already exists for this user"
        
        # Store vault configuration in local state (vault owner's data)
        # This requires the vault owner to have opted in to the application
        self.heir[vault_owner] = heir
        self.heartbeat_interval[vault_owner] = heartbeat_interval
        self.last_heartbeat[vault_owner] = Global.latest_timestamp
        
        # Mark this account as a vault owner in box storage
        self.vault_owners[vault_owner] = UInt64(1)  # 1 = vault exists
        
        # Initialize vault balance in box storage (start with 0, user deposits separately)
        self.vault_balances[vault_owner] = UInt64(0)
        
        # Update global counter
        current_total, exists = self.total_vaults.maybe()
        if exists:
            self.total_vaults.value = current_total + UInt64(1)
        else:
            self.total_vaults.value = UInt64(1)

    @abimethod()
    def deposit_funds(self, payment: gtxn.PaymentTransaction) -> None:
        """
        Deposit funds into an existing vault.
        Vault User must send a payment transaction in the same transaction group.
        The payment must be from the vault owner to the contract address.
        
        Payment transaction is verified:
        - payment.sender == vault_owner (Txn.sender)
        - payment.receiver == Global.current_application_address
        - payment.amount > 0
        
        Args:
            payment: Payment transaction from the transaction group (must be gtxn[i] where i is the payment transaction index)
        """
        vault_owner = Txn.sender
        
        # Verify vault exists by checking vault_owners BoxMap
        assert vault_owner in self.vault_owners, "Vault does not exist. Call setup_vault first"
        
        # Verify payment transaction properties
        assert payment.sender == vault_owner, "Payment must be from vault owner"
        assert payment.receiver == Global.current_application_address, "Payment must be to contract address"
        assert payment.amount > UInt64(0), "Payment amount must be greater than zero"
        
        # Update vault balance in box storage
        current_balance = self.vault_balances[vault_owner]
        self.vault_balances[vault_owner] = current_balance + payment.amount

    @abimethod()
    def update_heir(self, new_heir: Account) -> None:
        """
        Update the heir address for an existing vault.
        Only the Vault User (vault owner) can update their heir.
        
        Args:
            new_heir: New trusted address (Heir) to inherit funds
        """
        vault_owner = Txn.sender
        
        # Verify vault exists
        assert vault_owner in self.vault_owners, "Vault does not exist"
        
        # Critical: Vault owner cannot be their own heir
        assert vault_owner != new_heir, "Vault owner cannot be their own heir"
        
        # Update heir in local state
        self.heir[vault_owner] = new_heir

    @abimethod()
    def update_heartbeat_interval(self, new_interval: UInt64) -> None:
        """
        Update the heartbeat interval for an existing vault.
        Only the Vault User can update their heartbeat interval.
        
        Args:
            new_interval: New heartbeat interval in seconds (3 months to 1 year)
        """
        # Validate heartbeat interval is within allowed range (3 months to 1 year)
        assert new_interval >= UInt64(MIN_HEARTBEAT_INTERVAL_SECONDS), "Heartbeat interval too short (min 3 months)"
        assert new_interval <= UInt64(MAX_HEARTBEAT_INTERVAL_SECONDS), "Heartbeat interval too long (max 1 year)"
        
        vault_owner = Txn.sender
        
        # Verify vault exists
        assert vault_owner in self.vault_owners, "Vault does not exist"
        assert vault_owner in self.heartbeat_interval, "Vault configuration not found"
        
        # Update interval in local state
        self.heartbeat_interval[vault_owner] = new_interval

    @abimethod()
    def heartbeat(self) -> None:
        """
        Update the last heartbeat timestamp to indicate Vault User activity.
        This resets the inactivity timer and prevents funds from being transferred to the Heir.
        Only the Vault User can send heartbeats.
        """
        vault_owner = Txn.sender
        
        # Verify vault exists
        assert vault_owner in self.vault_owners, "Vault does not exist"
        assert vault_owner in self.last_heartbeat, "Vault configuration not found"
        
        # Update last heartbeat timestamp in local state
        self.last_heartbeat[vault_owner] = Global.latest_timestamp

    @abimethod()
    def claim_funds(self, vault_owner: Account) -> None:
        """
        Transfer funds to the Heir if the Vault User has been inactive beyond the heartbeat interval.
        Only the designated Heir can claim funds for a specific vault.
        This can be called by anyone, but only the Heir will receive the funds.
        
        Args:
            vault_owner: The Vault User account whose vault funds should be claimed
        """
        # Verify vault exists (check vault_owners BoxMap first)
        assert vault_owner in self.vault_owners, "Vault does not exist for this user"
        
        # Verify vault configuration exists in local state
        assert vault_owner in self.heir, "Vault configuration not found"
        assert vault_owner in self.last_heartbeat, "Heartbeat data missing"
        assert vault_owner in self.heartbeat_interval, "Interval data missing"
        
        # Get vault data from local state
        heir = self.heir[vault_owner]
        last_heartbeat = self.last_heartbeat[vault_owner]
        heartbeat_interval = self.heartbeat_interval[vault_owner]
        
        # Get vault balance from box storage
        assert vault_owner in self.vault_balances, "Vault balance not found"
        vault_balance = self.vault_balances[vault_owner]
        
        # Verify caller is the designated Heir
        assert Txn.sender == heir, "Only the designated heir can claim funds"
        
        # Check if Vault User has been inactive beyond the heartbeat interval
        time_since_heartbeat = Global.latest_timestamp - last_heartbeat
        assert time_since_heartbeat >= heartbeat_interval, "Inactivity period not yet reached"
        
        # Verify there are funds to transfer
        assert vault_balance > UInt64(0), "No funds to transfer"
        
        # Transfer funds to Heir via inner transaction
        itxn.Payment(
            sender=Global.current_application_address,
            receiver=heir,
            amount=vault_balance,
            fee=0,  # Fee paid by outer transaction
        ).submit()
        
        # Clear vault data after successful transfer
        # Clear local state (vault owner can opt-out separately if desired)
        del self.heir[vault_owner]
        del self.last_heartbeat[vault_owner]
        del self.heartbeat_interval[vault_owner]
        
        # Clear box storage
        del self.vault_balances[vault_owner]
        del self.vault_owners[vault_owner]
        
        # Update global counter
        current_total, exists = self.total_vaults.maybe()
        if exists and current_total > UInt64(0):
            self.total_vaults.value = current_total - UInt64(1)

    @abimethod()
    def withdraw_funds(self, amount: UInt64) -> None:
        """
        Allow the Vault User to withdraw funds from their vault.
        Only the Vault User (vault owner) can withdraw their funds.
        
        Args:
            amount: Amount to withdraw from the vault
        """
        assert amount > UInt64(0), "Amount must be greater than zero"
        
        vault_owner = Txn.sender
        
        # Verify vault exists
        assert vault_owner in self.vault_owners, "Vault does not exist"
        assert vault_owner in self.heir, "Vault configuration not found"
        assert vault_owner in self.vault_balances, "Vault balance not found"
        
        # Get current balance from box storage
        current_balance = self.vault_balances[vault_owner]
        
        # Verify sufficient balance
        assert current_balance >= amount, "Insufficient balance in vault"
        
        # Update vault balance in box storage
        new_balance = current_balance - amount
        self.vault_balances[vault_owner] = new_balance
        
        # Transfer funds back to Vault User via inner transaction
        itxn.Payment(
            sender=Global.current_application_address,
            receiver=vault_owner,
            amount=amount,
            fee=0,  # Fee paid by outer transaction
        ).submit()

    @abimethod()
    def get_vault_info(self, vault_owner: Account) -> tuple[Account, UInt64, UInt64, UInt64]:
        """
        Get vault information for a Vault User.
        Can be called by anyone to query vault information.
        
        Args:
            vault_owner: The Vault User account to query vault information for
            
        Returns:
            Tuple of (heir_address, last_heartbeat_timestamp, heartbeat_interval, vault_balance)
        """
        # Verify vault exists
        assert vault_owner in self.vault_owners, "Vault does not exist for this user"
        assert vault_owner in self.heir, "Vault configuration not found"
        
        # Get data from local state
        heir = self.heir[vault_owner]
        last_heartbeat = self.last_heartbeat[vault_owner]
        heartbeat_interval = self.heartbeat_interval[vault_owner]
        
        # Get balance from box storage
        if vault_owner in self.vault_balances:
            vault_balance = self.vault_balances[vault_owner]
        else:
            vault_balance = UInt64(0)
        
        return (
            heir,
            last_heartbeat,
            heartbeat_interval,
            vault_balance,
        )

    @abimethod()
    def get_total_vaults(self) -> UInt64:
        """
        Get the total number of active vaults.
        
        Returns:
            Total number of active vaults
        """
        total, exists = self.total_vaults.maybe()
        if exists:
            return total
        else:
            return UInt64(0)